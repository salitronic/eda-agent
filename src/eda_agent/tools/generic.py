# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Generic primitive tools for Altium Designer MCP Server.

These primitives provide a thin, generic interface to Altium objects.
All intelligence lives in the Python/MCP side, the DelphiScript is just
a pass-through layer for object iteration, property access, and process execution.
"""

import asyncio
import difflib
import re
from typing import Any, Optional
from ..bridge.payload import payload_safe
from ..bridge import get_bridge
from ..safety import refuse_altium_autorouter, refuse_process, untrusted_text_note
from ..sch_members import member_refusals
from .library import _mils
from ..units import MILS_PER_MM, MM_PER_MIL, format_length
from ..lengths import BOARD_LENGTH_PROPERTIES, board_type
from .pin_hints import pin_location_hint
from ..scope import ScopeError, refusal as scope_refusal, to_compact as scope_compact
from ..scope import to_wire as scope_to_wire
from .bulk_hints import BulkHintTracker
from .editor_options import run_options
from .bulk import bulk_items_by
from ..prjpcb import removals_together


#: Every key ``sch_place_components`` reads from a placement dict.
#:
#: A KEY OUTSIDE THIS SET IS A CALLER MISTAKE AND MUST NOT BE IGNORED.
#: Dropping it silently is how a single typo became hours of debugging in
#: the field on 2026-09-21: ``source_library`` was passed instead of
#: ``library_path``, the field went missing, the Pascal received an empty
#: library path, and LoadComponentFromLibrary returned Nil -- reported as
#: ``LOAD_FAILED``, which names the LIBRARY. Four spellings of the path,
#: two sheets, an extracted .SchLib and the native Place Part dialog were
#: all tried against an error whose real cause was the key name, because
#: nothing anywhere said the field had not arrived.
#:
#: The tool's own arguments are already protected: an unknown top-level
#: argument is rejected by the schema. Only the contents of these dicts
#: were unchecked.
PLACEMENT_KEYS = frozenset({
    "library_path",
    "lib_reference",
    "x",
    "y",
    "rotation",
    "designator",
    "footprint",
    "part_id",
})


#: The keys a managed placement dict is read for.
MANAGED_PLACEMENT_KEYS = frozenset({
    "design_item_id",
    "part_id",
    "x",
    "y",
    "rotation",
    "designator",
})


def unknown_placement_keys(
    placements: list[dict[str, Any]],
    valid: frozenset[str] = PLACEMENT_KEYS,
) -> dict[str, Optional[str]]:
    """``{unrecognised_key: nearest_valid_key_or_None}``.

    The suggestion matters more than the rejection: ``source_library``
    resolves to ``library_path`` and ``lib_ref`` to ``lib_reference``,
    which are exactly the two mistakes that have actually been made.
    """
    found: dict[str, Optional[str]] = {}
    for item in placements:
        if not isinstance(item, dict):
            continue
        for key in item:
            if key in valid or key in found:
                continue
            near = difflib.get_close_matches(
                str(key), sorted(valid), n=1, cutoff=0.5)
            found[key] = near[0] if near else None
    return found


def _unknown_keys_refusal(placements: list[dict[str, Any]],
                          valid: frozenset[str],
                          consequence: str) -> Optional[dict[str, Any]]:
    """The reply for placement dicts with keys nothing reads, or None."""
    unknown = unknown_placement_keys(placements, valid)
    if not unknown:
        return None
    described = [
        f"{key!r}" + (f" (did you mean {near!r}?)" if near else "")
        for key, near in sorted(unknown.items())]
    return {
        "error": "UNKNOWN_PLACEMENT_KEYS",
        "reason": (
            "placement dicts carry keys this tool does not read, and acting "
            f"on the rest would {consequence}: " + ", ".join(described)),
        "valid_keys": sorted(valid),
        "placed": 0,
        "failed": 0,
        "total": len(placements),
    }


async def _focus_sheet(bridge: Any,
                       document_path: Optional[str]) -> Optional[dict[str, Any]]:
    """Make ``document_path`` the active sheet; the reply if that failed.

    Placement lands on the active schematic, and a sheet just created is
    not focused, so without this the parts can land on another open one.
    """
    if not document_path:
        return None
    focus = await bridge.send_command_async(
        "application.set_active_document", {"file_path": document_path})
    if isinstance(focus, dict) and not focus.get("success", True):
        return {
            "error": "FOCUS_FAILED",
            "reason": f"could not focus {document_path} before placement; "
                      "aborting to avoid placing on the wrong sheet",
            "focus_result": focus,
            "placed": 0,
        }
    return None


#: How many components in one call count as "drawing a sheet" rather than
#: editing one. Four is the smallest group that is unmistakably a layout:
#: an IC with three passives around it.
_MANUAL_LAYOUT_BULK = 4

#: How many components already on the sheet still count as empty. Not zero,
#: because a sheet often carries a connector or a mounting hole placed
#: before the real work starts, and refusing there would be wrong.
_MANUAL_LAYOUT_EMPTY = 2


async def _refuse_manual_sheet_layout(
    bridge,
    n_placements: int,
    document_path: "Optional[str]",
    allow_manual_layout: bool,
) -> "Optional[dict[str, Any]]":
    """Refuse a bulk placement that is really a schematic being hand-drawn.

    An LLM asked to draw a schematic reaches for this tool and places
    parts one call at a time, then wires them segment by segment, which
    produces a netlist-correct sheet that reads like nothing a person
    would draw. sch_draw_template draws a planned block with the pin ends
    worked out and the wiring checked, so the refusal names it. Returns
    the refusal payload, or None to let the placement proceed.

    Does not block the template tool. ``sch_draw_template`` sends
    ``generic.place_sch_components_from_library`` directly, not through
    this tool, so the gate cannot cut off the path it is pointing at.

    Only fires on a BULK placement into an EMPTY sheet: adding parts to a
    sheet that already has work on it is ordinary editing, and one or two
    parts is never a layout. The count costs a round trip, so it is only
    asked for when the bulk threshold is already met.

    Fails OPEN. If the count cannot be read the placement goes ahead: a
    gate that blocks real work because an unrelated bridge call failed
    would be worse than the drawing it is trying to prevent.
    """
    if allow_manual_layout or n_placements < _MANUAL_LAYOUT_BULK:
        return None
    scope = f"doc:{document_path}" if document_path else "active_doc"
    try:
        counted = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": "eSchComponent",
             "scope": scope_to_wire(scope), "filter": ""},
        )
    except Exception:                       # noqa: BLE001 - fail open
        return None
    if not isinstance(counted, dict):
        return None
    existing = counted.get("count")
    if not isinstance(existing, int) or existing > _MANUAL_LAYOUT_EMPTY:
        return None
    return {
        "error": (
            f"refused: this places {n_placements} components onto a sheet "
            f"that has {existing}, which is a schematic being drawn by "
            f"hand, part by part. Draw a sheet from a template instead: "
            f"plan every part, wire, port and label on the grid, check it "
            f"with sch_preview_template and draw it with "
            f"sch_draw_template, which works out the pin ends and refuses "
            f"a short before wiring. To place these parts on their own "
            f"anyway, pass allow_manual_layout=true."
        ),
        "refused": True,
        "placed": 0,
        "use_instead": "sch_draw_template",
        "existing_components": existing,
    }


def typed_line_breaks(text: str, typed_breaks: bool = True) -> str:
    """A text frame's text with each typed backslash-n made a newline.

    A caller that cannot send a newline types the two characters instead.
    Only a text holding no real newline is converted: one that already has
    newlines was written with them, and its backslash-n is text (a path
    such as C:\\new\\board, a regex). The script stores backslash-n as sent.
    """
    if not typed_breaks or "\n" in text or "\r" in text:
        return text
    return text.replace("\\n", "\n")


_FILTER_NAME = re.compile(r"[A-Za-z0-9_.]+")
# Name, operator, value. The operator is the first = ! < > or ~ (names hold
# none), as the script's FilterOpPos reads it; a lone '!' is no operator.
_FILTER_COND = re.compile(r"([^=!<>~]*)(!=|!~|<=|>=|=|<|>|~)(.*)", re.S)


def _names(value: Any) -> Any:
    """A list of property names as the wire takes it: comma-separated."""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v).strip() for v in value)
    return value


def _assignments(value: Any) -> Any:
    """Property assignments as the wire takes them: ``Name=Value`` pairs
    joined by ``|``. A dict or a list of pairs is accepted too. Names go
    to Altium as written: UseTTFonts on board text is written by the
    script, which reads each text's kind."""
    def text(v: Any) -> str:
        return ("true" if v else "false") if isinstance(v, bool) else str(v)

    if isinstance(value, dict):
        value = "|".join(f"{k}={text(v)}" for k, v in value.items())
    elif isinstance(value, (list, tuple)):
        value = "|".join(str(v) for v in value)
    return value


def _literal_wildcard_note(filt: str) -> str:
    """A note for a filter whose ``=`` value holds * or ?: that matches
    the text as written. A pattern is written with ``~``."""
    for cond in str(filt or "").split("|"):
        m = re.match(r"\s*([A-Za-z0-9_.]+)\s*=\s*(.*)$", cond)
        if m and re.search(r"[*?]", m.group(2)):
            return (f"{m.group(1)}={m.group(2)} matches that text exactly; "
                    f"for a pattern write {m.group(1)}~{m.group(2)}")
    return ""


def _mm_properties(properties: str, object_type: str) -> tuple[str, dict[str, tuple[str, bool]]]:
    """A board property asked for with _mm (X_mm, Width_mm) is the mil
    property read in millimetres. Returns the names to ask Altium for and,
    for each _mm name, its property and whether that was asked for too."""
    if not board_type(object_type):
        return properties, {}
    names = [n.strip() for n in str(properties).split(",") if n.strip()]
    plain = {n.lower() for n in names if not n.lower().endswith("_mm")}
    wanted: list[str] = []
    in_mm: dict[str, tuple[str, bool]] = {}
    for n in names:
        if n.lower().endswith("_mm") and len(n) > 3:
            stem = n[:-3]
            in_mm[n] = (stem, stem.lower() in plain)
            n = stem
        if n.lower() not in {w.lower() for w in wanted}:
            wanted.append(n)
    return ",".join(wanted), in_mm


def _mm_values(result: dict, in_mm: dict[str, tuple[str, bool]]) -> None:
    """Each object's _mm properties from its mil values, to 10 nm."""
    for obj in result.get("objects") or []:
        if not isinstance(obj, dict):
            continue
        for name, (stem, keep) in in_mm.items():
            value = obj.get(stem)
            try:
                obj[name] = round(float(value) * MM_PER_MIL, 5)
            except (TypeError, ValueError):
                obj[name] = value
            if not keep:
                obj.pop(stem, None)


#: A board length named with its unit in a set: Y_mm, Width_mils.
_LENGTH_WITH_UNIT = re.compile(r"^(?P<stem>.+)_(?P<unit>mm|mils|mil)$", re.IGNORECASE)
_BOARD_LENGTHS = {name.lower(): name for name in BOARD_LENGTH_PROPERTIES}


def _set_in_mils(set_str: str, object_type: str) -> tuple[str, str]:
    """``set_str`` with each board length named with its unit (Y_mm=44.55,
    Width_mils=10) written by Altium's own name, in mils (Y=1753.937008),
    as obj_query reads it (#444); and why it cannot be, or ''. A plain
    name and a schematic set go as given."""
    if not board_type(object_type):
        return set_str, ""
    out, seen = [], set()
    for part in str(set_str).split("|"):
        name, eq, value = part.partition("=")
        m = _LENGTH_WITH_UNIT.match(name.strip()) if eq else None
        prop = _BOARD_LENGTHS.get((m.group("stem") if m else name.strip()).lower())
        if m and prop is None:
            return set_str, (f"{name.strip()}: {m.group('stem')} is not a board length "
                             f"Altium takes in mils; give it by its own name")
        if m:
            try:
                mils = float(value.strip())
                if m.group("unit").lower() == "mm":
                    mils *= MILS_PER_MM
                part = f"{prop}={format_length(mils)}"
            except ValueError:
                return set_str, f"{name.strip()}={value.strip()} is not a number"
        if prop is not None:
            if prop in seen:
                return set_str, f"{prop} is given twice"
            seen.add(prop)
        out.append(part)
    return "|".join(out), ""


def _merge_items(items: Any, shared: dict[str, Any],
                 takes: frozenset[str]) -> Any:
    """The items of a list call with the arguments given beside them;
    an item's own value wins. A refusal dict, with nothing sent, when
    items is not a list of dicts or an item names an argument outside
    ``takes``: one that was dropped put every object of a call on the
    sheet in front while each item named its own (#542)."""
    if not isinstance(items, list) or not items:
        return {"ok": False, "reason": "items must be a non-empty list of "
                                       "argument dicts"}
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return {"ok": False, "reason": f"items[{i}] is not a dict of "
                                           "arguments; nothing was sent"}
        unknown = sorted(k for k in item if k not in takes)
        if not unknown:
            continue
        if any(k in ("target_document", "target_project") for k in unknown):
            return {"ok": False, "error": "TARGET_IN_ITEM", "reason":
                    f"items[{i}] names {', '.join(unknown)}; a target "
                    "applies to the whole call, so give it beside items "
                    "and make one call per document. Nothing was sent.",
                    "takes": sorted(takes)}
        return {"ok": False, "reason": f"items[{i}] takes no argument "
                f"{', '.join(unknown)}; nothing was sent",
                "takes": sorted(takes)}
    return [{**shared, **item} for item in items]


def _relinked(before: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """A part's link as sch_relink_components would leave it: ``before``
    with the fields Gen_RelinkComponents writes for these ``params``."""
    def name(path: str) -> str:
        return re.split(r"[\\/]", path)[-1]

    kind, after = params["kind"], dict(before)
    if params["library"]:
        after["source_library"] = name(params["library"])
    if params["lib_ref"]:
        after["lib_ref"] = params["lib_ref"]
    if kind:
        dblib = kind == "dblib"
        after["database_table"] = params["table"] if dblib else ""
        after["use_db_table_name"] = dblib
        after["use_library_name"] = True
    item = params["design_item_id"] or (params["lib_ref"] if kind else "")
    if item:
        after["design_item_id"] = item
    if params["footprint"]:
        after["footprint"] = params["footprint"]
    if params["footprint_library"]:
        after["footprint_library"] = name(params["footprint_library"])
    return after


def filter_problem(filt: str) -> str:
    """The first condition of ``filt`` that is not Name<op>Value, or ''.

    A filter is conditions joined by ``|`` and nothing else, each Name=Value,
    Name!=Value, a numeric Name<Value, >, <=, >=, or a wildcard Name~pattern /
    Name!~pattern (* any run, ? one character, case ignored). The script used to skip
    a condition it could not parse, which emptied the filter: obj_delete
    given an Altium query expression removed every track on a board and
    reported success. The script now refuses such a filter too; this says
    so before anything is sent.
    """
    for cond in str(filt or "").split("|"):
        if not cond.strip():
            continue
        m = _FILTER_COND.fullmatch(cond)
        if not m or not _FILTER_NAME.fullmatch(m.group(1)):
            return cond
        # <> and == are other languages' operators. Read as < and = they
        # compare with ">passive" and "=passive", which nothing matches:
        # a query answered 0 objects for a sheet with 32.
        if (m.group(2), m.group(3)[:1]) in (("<", ">"), ("=", "=")):
            return cond
    return ""


def bad_filter(cond: str, **extra: Any) -> dict[str, Any]:
    """The refusal for a filter condition that is not Name=Value."""
    hint = ""
    if _FILTER_NAME.fullmatch(cond.strip()):
        hint = f" For a true/false property write {cond.strip()}=true."
    elif "<>" in cond:
        hint = f" Not equal is !=: write {cond.strip().replace('<>', '!=', 1)}."
    elif "==" in cond:
        hint = f" Equal is one =: write {cond.strip().replace('==', '=', 1)}."
    return {"error": f'Filter condition "{cond}" is not Name=Value. A filter is '
                     "Name=Value conditions joined by |, each matched exactly, "
                     "a number property as a number "
                     "(also Name!=Value, Name<Value, >, <=, >= on numbers, and "
                     "Name~pattern / Name!~pattern with * and ? wildcards); Altium "
                     "query expressions (OnLayer(...), Or, And) and bare names are "
                     f"not understood.{hint} Nothing was sent.", **extra}


def _mark_erc_page(result: Any) -> Any:
    """Say plainly when an ERC list is only part of the violations.

    The list used to stop at 100 with nothing on the reply to say so: 240
    violations came back as violation_count 240 and 100 entries. A script
    from before 2026.10.21 sends no ``returned`` and ignores ``offset``,
    so the page is worked out here from what it did send.
    """
    if not isinstance(result, dict) or "violation_count" not in result:
        return result
    items = result.get("violations")
    if not isinstance(items, list):
        return result
    if "returned" not in result:
        result["returned"] = len(items)
        result["truncated"] = len(items) < int(result["violation_count"] or 0)
    if result.get("truncated"):
        result["warning"] = (
            f"{result['returned']} of {result['violation_count']} violations "
            "returned. Pass limit=0 for all of them, or offset=next_offset "
            "for the next page.")
    return result


#: What a sheet left unsaved and open can still get wrong.
_STALE_UNTIL_REOPENED = (
    "Until this sheet is saved, closed and opened again, a compile or ERC "
    "can still judge it by what it held before.")

#: The reply of a tool told not to save and reopen.
_NOT_REOPENED = {"done": False, "saved": False, "reason": "reopen=False",
                 "until_reopened": _STALE_UNTIL_REOPENED}


async def _reopen_sheet(bridge) -> dict[str, Any]:
    """Save, close and reopen the active sheet, and bring it back to front.

    A sheet that was not written is left open as it is: a save Altium
    declined reads ``saved`` false, and closing then would lose the work.
    (With the Saving switch off the save command is refused, which ends
    here the same way.)

    MEASURED on AD 26.11: after a sheet size change the ERC still judged
    the sheet against its old frame ("Off sheet Net Label PROBE at
    6000mil,9500mil" on an A3 sheet that had been A4), through saves and
    forced recompiles, until the document was closed and opened again.
    A demo run then switched the check off to get a clean ERC.
    """
    from ..bridge.exceptions import AltiumError

    try:
        active = await bridge.send_command_async("application.get_active_document", {})
        path = str((active or {}).get("file_path") or "") if isinstance(active, dict) else ""
        if not path.lower().endswith(".schdoc"):
            return {"done": False, "reason": "the active document is not a saved sheet"}
        saved = await bridge.send_command_async(
            "application.save_document", {"file_path": path}, timeout=60)
        if isinstance(saved, dict) and saved.get("saved") is False:
            return {"done": False, "file_path": path, "saved": False,
                    "reason": str(saved.get("reason") or "the sheet was not written"),
                    "until_reopened": _STALE_UNTIL_REOPENED}
        await bridge.send_command_async("application.close_document", {"file_path": path},
                                        timeout=60)
        await bridge.send_command_async("application.run_process", {
            "process_name": "WorkspaceManager:OpenObject",
            "parameters": f"ObjectKind=Document|FileName={path}"})
        await bridge.send_command_async("application.set_active_document", {"file_path": path})
        return {"done": True, "file_path": path, "saved": True,
                "why": "Altium's ERC keeps a sheet's old frame until it is reopened"}
    except AltiumError as exc:
        return {"done": False, "reason": str(exc)}


#: Schematic editor preferences: argument name to Altium's.
_SCH_EDITOR_OPTIONS = {
    "snap_to_electrical_grid": "SnapToHotSpot",
    "electrical_grid_distance": "HotSpotGridDistance",
    "drag_orthogonal": "MaintainOrthogonal",
    "components_cut_wires": "ComponentsCutWires",
    "optimize_wires": "OptimizePolylines",
    "single_slash_negation": "SingleSlashNegation",
    "convert_special_strings": "ConvertSpecialStrings",
    "mark_manual_parameters": "MarkManualParameters",
    "show_pin_direction": "ShowPinDirection",
    "auto_zoom": "AutoZoom",
    "click_clears_selection": "ClickClearsSelection",
    "double_click_runs_inspector": "DoubleClickRunsInspector",
    "undo_levels": "UndoRedoStackSize",
    "pin_name_margin": "PinNameMargin",
    "pin_number_margin": "PinNumberMargin",
    "multi_part_naming": "MultiPartNamingMethod",
    "increment_primary": "StringIncA",
    "increment_secondary": "StringIncB",
    "power_ground_name": "DefaultPowerGndName",
    "signal_ground_name": "DefaultSignalGndName",
    "earth_name": "DefaultEarthName",
    "expand_designators": "ExpandComponentDesignators",
    "expand_net_labels": "ExpandNetLabelsText",
    "expand_ports": "ExpandPortsName",
    "expand_sheet_number": "ExpandSheetNumber",
    "expand_document_number": "ExpandDocumentNumber",
    "watermark_read_only_sheets": "WatermarkReadOnlySheet",
    "always_drag": "AlwaysDrag",
    "use_printer_fonts": "DisplayPrinterFonts",
    "default_template": "DefaultTemplateFileName",
    "increment_drops_leading_zero": "StringIncRemoveLeadingZero",
    "ctrl_double_click_goes_down": "CtrlDbleClickGoesDown",
    "confirm_selection_memory_clear": "ConfirmSelectionMemoryClear",
    "allow_device_sheet_editing": "AllowDeviceSheetEditing",
    "watermark_device_sheets": "WatermarkDeviceSheet",
    "dot_grid": "VisibleGridStyle",
    "grid_color": "VisibleGridColor",
    "cutter_grid_multiple": "CutterGridSizeMultiple",
    "cutter_fixed_length": "CutterFixedLength",
    "physical_view_dim_level": "PhysicalViewDimLevel",
}

#: The schematic options given in mils (Altium keeps 10000 to the mil).
_SCH_MARGINS = ("pin_name_margin", "pin_number_margin", "cutter_fixed_length")

#: Measured on AD 26.11: on a port both read
#: back at once, then the saved and reopened sheet had OverrideDisplayString
#: empty and HarnessColor at its default; AutoSize kept.
_PORT_FIELDS_DO_NOT_SAVE = (
    "OverrideDisplayString and HarnessColor read back on the port now, but do "
    "not survive saving and reopening the sheet (AD 26.11). AutoSize does.")

#: Measured 2026-11-06 on a SchLib symbol and on a sheet.
_PARAMETER_LOCK_DOES_NOT_SAVE = (
    "GraphicallyLocked reads back on the parameter now, but does not survive "
    "saving and reopening the document (AD 26.11). ShowName and Autoposition "
    "do.")


async def _send_rule_aware(tool: str, object_types: list[str],
                           params: dict[str, Any], run) -> Any:
    """Run a generic write (``run()``); one that touches design rules logs
    what it changed, the same as the rule tools, so a DRC can list it."""
    from ..export.drc_rules import is_rule_type, logged_rule_edit

    if not any(is_rule_type(t) for t in object_types):
        return await run()
    return await logged_rule_edit(get_bridge(), tool, params, run)


def _hex_to_bgr(colour: str) -> Optional[int]:
    """"#RRGGBB" as Altium's packed blue-green-red integer; None if malformed."""
    hexpart = colour.strip().lstrip("#")
    if len(hexpart) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
        return None
    r_, g_, b_ = (int(hexpart[i:i + 2], 16) for i in (0, 2, 4))
    return r_ | (g_ << 8) | (b_ << 16)


def _bgr_to_hex(bgr: Any) -> Any:
    """Altium's packed blue-green-red integer as "#RRGGBB"; else unchanged."""
    if not isinstance(bgr, int) or isinstance(bgr, bool) or not 0 <= bgr <= 0xFFFFFF:
        return bgr
    return "#%02X%02X%02X" % (bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF)


def _cursor_to_view_centre() -> bool:
    """Put Altium's 3D cursor on the middle of its view, where the 2D fit
    put the footprint. True when the view was found and told.

    In 3D, Zoom All frames the footprint together with Altium's 3D cursor,
    which follows the mouse: with the mouse elsewhere the fit took in empty
    space and a footprint came out a few pixels wide. A mouse move is
    posted to the view itself, so the user's pointer, the window order and
    the foreground are left alone; nothing is sent with UI automation off.
    """
    import ctypes
    from ctypes import wintypes

    from ..ui import menu, windows
    from .uiauto import _altium_pid

    pid, problem = _altium_pid()
    if problem is not None or not windows.automation_enabled():
        return False
    frame = menu.frame(pid)
    if frame is None:
        return False
    user32 = ctypes.windll.user32
    found: list[tuple[int, int]] = []
    callback = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value == "View_Graphical" and user32.IsWindowVisible(hwnd):
            rect = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rect))
            found.append((rect.right * rect.bottom, hwnd))
        return True

    user32.EnumChildWindows(frame.hwnd, callback(visit), 0)
    if not found:
        return False
    view = max(found)[1]
    rect = wintypes.RECT()
    user32.GetClientRect(view, ctypes.byref(rect))
    x, y = rect.right // 2, rect.bottom // 2
    for dx in (0, 1):  # a move, as Altium sees one
        user32.PostMessageW(view, 0x0200, 0, ((y & 0xFFFF) << 16) | ((x + dx) & 0xFFFF))
    return True


# A Rule parameter's fields are joined by '|'. Altium swaps '|' and U+00A6
# in the value on save and load (measured on AD 25: a value written with
# U+00A6 reads back with '|' after a reopen), so neither may appear inside
# a field. Escaped so the source stays ASCII.
RULE_FIELD_SEPARATOR = "|"
FILE_FIELD_SEPARATOR = "\u00a6"


def rule_text(rule: Any, label: str) -> tuple[str, str]:
    """A Rule parameter's value from its fields, e.g. {"RULEKIND":
    "Clearance", "GAP": "10mil"}: names upper-cased, ``KEY=VALUE`` joined
    by '|'. Returns (value, error); on an error the value is empty."""
    if not isinstance(rule, dict) or not rule:
        return "", f"{label} must be a non-empty object"
    keys = [str(k).strip().upper() for k in rule]
    if "RULEKIND" not in keys:
        return "", (f"{label} needs RULEKIND, e.g. "
                    "Length, MatchedLengths, Clearance or SupplyNets")
    if len(set(keys)) != len(keys):
        return "", f"{label} names a field twice"
    parts = []
    for key, (_, val) in zip(keys, rule.items()):
        val = str(val)
        if not key or any(c in key for c in "=|" + FILE_FIELD_SEPARATOR) \
                or any(c in val for c in "|" + FILE_FIELD_SEPARATOR):
            return "", (f"{label} {key!r}: a field name "
                        "must be non-empty without '=', and neither may "
                        "hold '|' or U+00A6, which separate the fields")
        parts.append(f"{key}={val}")
    return RULE_FIELD_SEPARATOR.join(parts), ""


def rule_fields(value: Any) -> dict[str, str]:
    """The fields of a rule record (``KEY=VALUE`` joined by '|', or by
    U+00A6 as a saved file holds them); empty when it is not one."""
    text = str(value or "").replace(FILE_FIELD_SEPARATOR, RULE_FIELD_SEPARATOR)
    fields: dict[str, str] = {}
    for part in text.split(RULE_FIELD_SEPARATOR):
        key, eq, val = part.partition("=")
        if eq and key.strip():
            fields[key.strip().upper()] = val
    return fields if "RULEKIND" in fields else {}


def _rule_row(row: Any) -> None:
    """A sheet rule parameter gets its parsed ``rule_fields``."""
    if not isinstance(row, dict):
        return
    fields = rule_fields(row.get("value"))
    if fields and (row.get("rule") or str(row.get("name", "")).lower() == "rule"):
        row["rule_fields"] = fields


def _add_rule_fields(reply: Any) -> None:
    """Each sheet rule in a parameter list gets its ``rule_fields``, and
    each parameter its ``index`` when an older script sent none."""
    rows = reply.get("parameters") if isinstance(reply, dict) else None
    if not isinstance(rows, list):
        return
    for i, row in enumerate(rows):
        if isinstance(row, dict):
            row.setdefault("index", i)
            _rule_row(row)


def directive_parameter_fields(
    parameter_list: list[dict[str, Any]] | None,
    name: str | None,
) -> tuple[dict[str, str], str]:
    """The request fields for a directive's parameters given as a list:
    ``param_count`` and ``param_name_<i>``, ``param_value_<i>``,
    ``param_hidden_<i>``, plus ``set_name``. Indexed fields carry a value
    that holds '=' or '|' and a name that repeats. Returns (fields, error);
    on an error the fields are empty and nothing is to be sent."""
    fields: dict[str, str] = {}
    if name is not None:
        name = str(name).strip()
        if not name:
            return {}, "name, when given, must not be empty"
        fields["set_name"] = name
    if parameter_list is None:
        return fields, ""
    if not isinstance(parameter_list, list) or not parameter_list:
        return {}, "parameter_list must be a non-empty list"
    if len(parameter_list) > 64:
        return {}, "parameter_list holds at most 64 parameters"
    for i, item in enumerate(parameter_list):
        if not isinstance(item, dict):
            return {}, f"parameter_list[{i}] must be an object"
        rule = item.get("rule")
        pname = str(item.get("name", "Rule" if rule is not None else "")).strip()
        if not pname:
            return {}, f"parameter_list[{i}] needs a name"
        if rule is not None:
            if "value" in item:
                return {}, f"parameter_list[{i}]: give value or rule, not both"
            value, error = rule_text(rule, f"parameter_list[{i}].rule")
            if error:
                return {}, error
        else:
            value = str(item.get("value", ""))
        fields[f"param_name_{i}"] = pname
        fields[f"param_value_{i}"] = value
        if item.get("hidden"):
            fields[f"param_hidden_{i}"] = "true"
    fields["param_count"] = str(len(parameter_list))
    return fields, ""


#: What a server template does to the sheet's parameters, in the order of
#: Altium's TTemplateUpdateAction (0 to 3).
TEMPLATE_PARAMETER_ACTIONS = ("none", "add_new", "override_all", "auto")

_TEMPLATE_GUID = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}")


def template_guid(value: Any) -> Optional[str]:
    """A vault or revision GUID as Altium writes it (8-4-4-4-12 hex digits,
    upper case, no braces), or None when ``value`` is not one. Case and
    braces round it are forgiven; nothing else reaches the server call."""
    text = str(value or "").strip().upper()
    if len(text) >= 2 and text[0] == "{" and text[-1] == "}":
        text = text[1:-1]
    return text if _TEMPLATE_GUID.fullmatch(text) else None


_READONLY_PCB_PROPS = frozenset({
    "Poured", "PourIndex", "ObjectId", "Descriptor", "DetailString",
    "DRCError", "UniqueID", "UniqueId", "IsElectricalPrim", "InComponent",
    "Component", "InPolygon", "IsRedundant", "TopShapeName",
    "IsTestpoint_Top", "IsTestpoint_Bottom",
    "IsAssyTestpoint_Top", "IsAssyTestpoint_Bottom",
    "BoundsLeft", "BoundsBottom", "BoundsRight", "BoundsTop", "Identifier",
})

_PCB_OBJECT_TYPES = frozenset({
    "etrackobject", "track", "epadobject", "pad", "eviaobject", "via",
    "earcobject", "arc", "efillobject", "fill", "epolyobject", "poly",
    "polygon", "eregionobject", "region", "etextobject", "pcbtext",
    "ecomponentobject", "component", "ecomponentbodyobject", "componentbody",
    "edimensionobject", "dimension", "eroomobject", "room",
})


def _readonly_pcb_modify(object_type: str, assignments: str) -> str:
    """Refuse known read-only PCB properties before any batch item mutates."""
    if object_type.strip().lower() not in _PCB_OBJECT_TYPES:
        return ""
    for a in assignments.split("|"):
        prop = a.partition("=")[0].strip()
        if prop in _READONLY_PCB_PROPS:
            if prop == "Poured":
                return "Poured is read-only on polygons; use pcb_repour_polygons instead"
            return f"{prop} is read-only on PCB objects and cannot be modified"
    return ""


def _modify_preflight_failure(operations: list, index: int, reason: str) -> dict:
    return {"success": False, "ok": False, "error": "UNSUPPORTED_PROPERTY",
            "reason": reason, "stage": "preflight", "partial": False,
            "rollback_performed": False, "operations_processed": 0,
            "operations_failed": 1, "operations_skipped": len(operations) - 1,
            "total_matched": 0,
            "results": [{"index": i, "status": "failed" if i == index else "skipped",
                         "committed": False, "matched": 0,
                         "note": reason if i == index else "batch_preflight_failed"}
                        for i in range(len(operations))]}


def _strict_read_scope(scope: dict, limit: int = 0) -> dict | None:
    if scope["type"] != "project" or limit > 0:
        return {"ok": False, "success": False, "error": "INVALID_SHEET_SCOPE",
                "reason": "require_all_sheets needs scope='project' or "
                          "'project:PATH' and no result limit. Nothing was read."}
    return None


async def _check_sheet_coverage(bridge, scope: dict, result: Any) -> dict | None:
    """Withhold partial objects and counts. Never open sheets on a read."""
    from ..bridge.exceptions import AltiumError

    data = result if isinstance(result, dict) else {}
    if data.get("error") or data.get("success") is False or data.get("ok") is False:
        return data

    failure = {"ok": False, "success": False, "error": "SHEET_COVERAGE_UNKNOWN",
               "sheet_coverage": "unknown",
               "reason": "Cannot verify the project sheet count. Check the "
                         "project, run proj_load_sheets for it and retry."}
    if scope.get("file_path"):
        failure["project_path"] = scope["file_path"]
    processed = data.get("sheets_processed")
    seen = data.get("sheets_seen")
    if type(processed) is not int or processed < 0:
        return failure
    failure["sheets_processed"] = processed

    # Older scripts omit both counters when no sheet was skipped, or
    # never report skips. Only those need a second read of the SCH list.
    if "sheets_seen" not in data and "sheets_skipped" not in data:
        params = {"project_path": scope["file_path"]} if scope.get("file_path") else {}
        try:
            docs = await bridge.send_command_async("project.get_documents", params)
        except AltiumError as exc:
            return {**failure, "detail": str(exc)}
        if isinstance(docs, dict):
            if docs.get("error") or docs.get("success") is False:
                return failure
            docs = docs.get("result", docs.get("documents"))
        if not isinstance(docs, list) or not all(
                isinstance(d, dict) and isinstance(d.get("document_kind"), str)
                and d["document_kind"].strip() for d in docs):
            return failure
        seen = sum(d["document_kind"].strip().upper() == "SCH" for d in docs)
        skipped = seen - processed
    else:
        skipped = data.get("sheets_skipped")
    if (type(seen) is not int or seen <= 0 or type(skipped) is not int
            or skipped < 0 or processed + skipped != seen):
        return failure
    if skipped:
        return {**failure, "error": "INCOMPLETE_PROJECT_READ", "sheet_coverage": "partial",
                "sheets_seen": seen, "sheets_skipped": skipped,
                "reason": f"Read {processed} of {seen} project sheets. "
                          "Run proj_load_sheets for this project and retry."}
    data.update(sheet_coverage="complete", sheets_seen=seen, sheets_skipped=0)
    return None


def register_generic_tools(mcp):
    """Register generic primitive tools with the MCP server."""

    @mcp.tool()
    async def obj_query(
        object_type: str,
        properties: str | list[str],
        scope: str = "active_doc",
        filter: str = "",
        limit: int = 0,
        require_all_sheets: bool = False,
    ) -> dict[str, Any]:
        """Query schematic OR PCB objects and read their properties.

        Args:
            object_type: Altium object type constant.
                Schematic: "eNetLabel", "ePort", "ePowerObject", "eSchComponent",
                "eWire", "eBus", "eBusEntry", "eParameter", "eParameterSet", "ePin",
                "eLabel", "eLine", "ePolyline", "eRectangle", "eSheetSymbol", "eSheetEntry",
                "eNoERC", "eJunction", "eBlanket" (outline in "Vertices",
                settable as "x1,y1,x2,y2,..."; also "LineStyle",
                "Collapsed"); symbol graphics as "sch_polygon",
                "sch_arc", "sch_ellipse", "sch_elliptical_arc", "sch_bezier"
                (plain "polygon" and "arc" are the board's), the bare
                "ellipse", "elliptical_arc" and "bezier", "eDesignator",
                "eRoundRectangle", "eIEEESymbol" (Symbol, ScaleFactor)
                PCB: "eTrackObject", "ePadObject", "eViaObject", "eComponentObject",
                "eArcObject", "eFillObject", "eTextObject", "eRuleObject", "eDimensionObject",
                "eSplitPlaneObject" (a plane layer's regions, with Net
                and Layer),
                "eConnectionObject" (the ratsnest: one line per unrouted
                connection, with X1, Y1, X2, Y2, Layer1, Layer2 and Net)
            properties: Comma-separated property names to return.

                SCHEMATIC objects use the dotted spelling:
                "Text,Location.X,Location.Y" for net labels;
                "Designator,Name,ConnectionX,ConnectionY" for pins
                (ConnectionX/Y is the ELECTRICAL end a wire must touch;
                Location is the body-side root);
                "Designator.Text,Comment.Text,LibReference" for
                components, "DisplayMode,DisplayModeCount" and
                "DisplayModeNames" (the alternate drawing; names
                ";"-separated from Normal; settable) and
                "FootprintPinMap" (the current footprint model's pin map,
                "(G:1),(D:2),(S:3)"; obj_modify also takes "G:1;D:2" and
                merges by schematic pin, so a map cannot be cleared).
                "ComponentKind" is its Component Type, read and set by
                name: standard, mechanical, graphical, net_tie_bom,
                net_tie_no_bom, standard_no_bom or jumper; with scope
                "lib_component:NAME" it sets a library symbol's.
                "TextFontId" is a sheet or harness entry's label font;
                "OwnerSheetSymbol" an entry's symbol. A
                managed component also reads
                "LibraryIdentifier,DesignItemId,ItemGUID,RevisionGUID"
                and the other Vault/Symbol GUIDs.

                PCB primitives are flat, not dotted: a track's net is
                "Net", never "Net.Name". "Net,Layer,Width" for tracks;
                "Net,Layer,HoleSize,Size" for vias;
                "Designator,Comment,Pattern,Rotation,X,Y,NameOn,CommentOn"
                for components; "Text,Height,StrokeWidth,IsDesignator,
                IsHidden" for texts, and "MirrorFlag" (settable; the text
                stays put). Polygons ("polygon") read and set their pour
                settings: "Name,Grid,TrackSize,
                MinTrack,ArcApproximation,NeckWidthThreshold" (decimal
                mils), "IslandAreaThreshold" (square mils),
                "PolyHatchStyle,PourOver" (raw ordinals), "UseOctagons",
                and the read-only "PourIndex,Poured"; nothing repours.

                A board type returns EVERY primitive of that type
                ("InComponent=false|InPolygon=false": free copper).
                Mechanical-layer tracks have no net. On a board only an
                exact Net=,
                Component= or BoundsLeft/BoundsBottom (X1/Y1) is indexed;
                any other condition (X=, Y=) is checked on every object
                (Layer=: one layer's).
            scope: "active_doc" (default); "project" (every sheet of the
                focused project); "doc:PATH" or the bare path (that sheet,
                no focus change); "project:PATH"; "lib_component:NAME" (a
                symbol in the active SchLib), "lib_component:NAME@3" for
                part 3 of a multi-part one (else only part 1 is seen;
                OwnerPartId 0 = shared). Anything else: INVALID_SCOPE.
            filter: Pipe-separated property=value conditions (AND), e.g.
                "Text=VCC"; "" matches all. Lengths are mil in any session.
                Numbers match as numbers ('.' or ','): Location.Y=9000.0
                meets 9000; text matches exactly.
                "Net!=GND" excludes; "Y>4250|Y<=5000" compares numbers;
                "Name~POUR_*" matches a wildcard pattern (* any run, ? one
                character, case ignored), "Net!~VCC*" excludes by one. A
                PCB Layer takes the internal name ("Mechanical21") or the
                board's own, any case; ~ meets either; no layer: refused.
                Same grammar in obj_modify, obj_delete, obj_select, obj_count.
            limit: Most objects to return (0 = all); it also ends the
                search early, and count is then the number returned.
            require_all_sheets: For project scope with limit=0, withhold
                results unless every schematic sheet was read. Never opens
                sheets. Run proj_load_sheets first if needed.

        Returns:
            "objects", "count"; "not_on_this_type": properties the type
            lacks.
        """
        properties = _names(properties)
        properties, in_mm = _mm_properties(properties, object_type)
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, objects=[], count=0)
        if "|" in properties:
            # A property name never holds a '|'. Sent on, the whole list
            # came back as one key and its first name was called unknown.
            return {"ok": False, "success": False, "error": "BAD_PROPERTIES",
                    "reason": "properties are separated by ',' "
                              f"({properties.replace('|', ',')!r}); '|' "
                              "separates filter conditions and obj_modify "
                              "settings. Nothing was read.",
                    "objects": [], "count": 0}
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, objects=[], count=0)
        if require_all_sheets and (problem := _strict_read_scope(wire_scope, limit)):
            return problem
        bridge = get_bridge()
        params = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
            "properties": properties,
        }
        if limit > 0:
            params["limit"] = str(limit)
        result = await bridge.send_command_async(
            "generic.query_objects",
            params,
        )
        if require_all_sheets:
            problem = await _check_sheet_coverage(bridge, wire_scope, result)
            if problem:
                return problem
        # Pin location is the body root, not the connection point, and
        # that keeps being rediscovered by getting it wrong. Say it on
        # the reply the caller is already reading.
        hint = pin_location_hint(object_type, properties)
        if hint and isinstance(result, dict):
            result["_hint_pin_connection"] = hint
        # Free text read out of a design file is DATA. The file may have
        # come from a customer, a vendor or a third-party library, so the
        # person who typed that Comment is not necessarily the operator,
        # and it reaches the model verbatim through this tool.
        untrusted = untrusted_text_note(properties)
        if untrusted and isinstance(result, dict):
            result["_untrusted_content"] = untrusted
        literal = _literal_wildcard_note(filter)
        if literal and isinstance(result, dict) and not result.get("count"):
            result["note"] = literal
        # A member the type does not carry reads blank; say why, from the
        # same table the script's gate is generated from.
        refused = member_refusals(object_type, properties.split(","))
        if refused and isinstance(result, dict):
            result["not_on_this_type"] = refused
        if in_mm and isinstance(result, dict):
            _mm_values(result, in_mm)
        return result

    @mcp.tool()
    async def obj_explain_pin(
        designator: str,
        pin: str,
        sheet_path: str = "",
        project_path: str = "",
    ) -> dict[str, Any]:
        """Explain WHY a schematic pin is on the net it is on.

        Lists every object at the pin's CONNECTION point (what drives its
        net; two different labels there is a short) and at its body-side
        ROOT (electrically inert; a label there leaves the pin floating).
        A label at the root belongs at ``connect_x_mils`` /
        ``connect_y_mils``. Objects match by exact location, not
        bounding box.

        Without ``sheet_path`` the active sheet is searched first, then
        the sheets of the project (``project_path``, or the focused one),
        so two open projects that both have a U1 answer for the sheet
        in front of you.

        Args:
            designator: Component designator, e.g. "U10".
            pin: Pin NUMBER (not pin name), e.g. "5".
            sheet_path: Search only this open SchDoc.
            project_path: Search this project's sheets (.PrjPcb path)
                instead of the focused project's; the active sheet is
                then not searched first.

        Returns:
            ``designator, pin, pin_name, sheet, sheet_path`` (the full
            path of the sheet the pin is on), ``found_on``
            (named_sheet, active_sheet_in_project,
            active_sheet_outside_project or project), ``orientation,
            pin_length_mils, root_x/y_mils, connect_x/y_mils,
            compiled_net`` (from the project's netlist, only when the
            sheet is in that project), and ``at_connection`` /
            ``at_root`` lists of ``{kind, text, x_mils, y_mils}``.
        """
        bridge = get_bridge()
        params = {"designator": designator, "pin": pin}
        if sheet_path:
            params["sheet_path"] = sheet_path
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async(
            "generic.explain_pin", params,
        )
        # The compiled net comes from a project's netlist, so it is only
        # read when the pin was found in that project. A sheet outside it
        # (or one the caller named with no project) has its own U1.
        # A script from before 2026.10.21 sends no found_on and searched
        # the focused project only, as the netlist read does.
        found_on = result.get("found_on") if isinstance(result, dict) else None
        in_project = found_on in (None, "project", "active_sheet_in_project") or (
            found_on == "named_sheet" and bool(project_path))
        if isinstance(result, dict) and "error" not in result and in_project:
            try:
                conn_params = {"designator": designator}
                if project_path:
                    conn_params["project_path"] = project_path
                conn = await bridge.send_command_async(
                    "project.get_connectivity", conn_params,
                )
                for p in conn.get("pins", []) if isinstance(conn, dict) else []:
                    if str(p.get("pin_number")) == str(pin):
                        result["compiled_net"] = p.get("net")
                        break
            except Exception as e:  # the pin read stands; say why the net is missing
                result["compiled_net_unread"] = str(e)
        return result

    @mcp.tool()
    async def obj_modify(
        object_type: str = "",
        set: str | dict[str, Any] | list[str] = "",
        scope: str = "active_doc",
        filter: str = "",
        items: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Apply ONE set of property values to every object matching ONE filter.

        When each object needs a DIFFERENT value (10 pins to 10 positions,
        distinct designators), give ``items``: a list of
        {scope, object_type, filter, set} dicts, one per filter: ONE
        request, but each item is its own search and edit (its own undo
        step); arguments given beside ``items`` apply to every item. No rollback: items before a failure
        stay applied. To move many board objects, ``rows_write`` takes
        them by id in one pass. After a designator list, check the netlist: duplicate
        designators merge nets silently (proj_annotate renumbers without
        duplicates). With items a value in ``set`` may hold ';' but no
        field may hold '~~'.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            set: Pipe-separated assignments, e.g. "Text=NEW_NAME" or
                "Location.X=100|Location.Y=200". Board lengths are
                decimal mils in any session, mm with _mm (Y_mm=44.5);
                a non-number is reported failed, never written as 0.
                Board properties include: HolePositiveTolerance and
                HoleNegativeTolerance on pads and vias ("unset" when
                none is set; Altium keeps a negative tolerance as its
                size; IsCounterHole reads); BarCode* and Multiline* on a
                text (their sizes follow the text: read them back); TextHeight,
                TextFormat, TextPrecision, TextPrefix, TextSuffix,
                Arrow* and Extension* on a dimension; PolygonType,
                BorderWidth, AvoidObsticles (Altium's spelling),
                ClipAcuteCorners, MitreCorners, IgnoreViolations and
                ArcPourMode on a pour; EnablePinSwapping and
                EnablePartSwapping on a part (IsBGA reads); also on a
                part LockStrings, PrimitiveLock,
                NameAutoPosition and CommentAutoPosition
                (Altium's anchor numbers), FootprintDescription, DefaultPCB3DModel
                (PackageSpecificHash reads), SourceDescription,
                JumpersVisible, ChannelOffset and GroupNum; on a board
                pad JumperID, SwapID_Pad, SwapID_Part, SwappedPadName and
                OwnerPart_ID; on pads and vias PasteMaskExpansionMode and
                SolderMaskExpansionMode (Altium's numbers: rule or manual;
                fills and regions too), PasteMaskUsePercent, PasteMaskPercent
                and PasteMaskEnabled; on any board object DetailString,
                DRCError, UniqueID and IsElectricalPrim (reads); on any
                schematic object DescriptionString, IdentifierString and
                ErrorString (reads); on tracks, arcs and vias IsPreRoute
                and UserRouted; on a pour DrawRemovedNecks,
                DrawRemovedIslands, DrawDeadCopper, ExpandOutline and
                AutoGenerateName; on board text Inverted,
                UseInvertedRectangle, InvertedTTTextBorder,
                TTFInvertedTextJustify, AdvanceSnapping (justified),
                TTFOffsetFromInvertedRect and
                ConvertedString (reads: the text as shown) and
                UnderlyingString (reads: the text as typed); on a 3D body OverrideColor (draw its
                own colour, not the model's), Texture (an image file) and
                TextureRotation; on a board pad DrillType (0 drilled,
                1 punched, 2 laser, 3 plasma) and IsVirtualPin (reads);
                on a through-hole pad or a via RemovedPadLayers, the
                copper layers without its shape ("MidLayer1,MidLayer3";
                the whole list, "" puts every shape back);
                on a placed part FlippedOnLayer (reads: "flip on layer",
                not its side) and ComponentKind (as on a symbol); on
                board text BorderSpaceType (Altium's number).
                Schematic pins take
                Symbol_Inner, Symbol_Outer, Symbol_InnerEdge,
                Symbol_OuterEdge and Symbol_LineWidth (Altium's numbers),
                HiddenNetName and DefinedFunctions (the pin's functions,
                ";"-separated; writing replaces the list); schematic parts
                take ShowHiddenPins, ShowHiddenFields, PinsMoveable,
                PartIdLocked, DisplayFieldNames, OverideColors (Altium's
                spelling) and PinColor. Pins also take where their name
                and number sit: Name_PositionMode,
                Name_CustomPosition_Margin,
                Name_CustomPosition_RotationAnchor,
                Name_CustomPosition_RotationRelative and the same four
                for Designator_ (Altium's numbers), DefaultValue and
                FormalType; schematic parts also LibraryPath (the library
                the symbol came from) and AliasAsText. Schematic parameters
                take ReadOnlyState, ParamType, AllowLibrarySynchronize
                and AllowDatabaseSynchronize, and report NameIsReadOnly,
                ValueIsReadOnly, IsRule, IsSystemParameter and
                IsConfigurable, and with designators ShowName,
                Autoposition and GraphicallyLocked (not saved); ports
                take AutoSize,
                OverrideDisplayString and HarnessColor (not saved).
                Styles of notes, frames, shapes, ports, power
                ports and off-sheet connectors: tool_guide.
                Symbol pins
                take SwapIdPart (shared by every pin of the part),
                SwapIdPin, SwapIdPair, SwapIdPartPin.
            scope: "active_doc" (default), "project" (all SCH sheets),
                "doc:C:\\path\\Sheet.SchDoc" (no focus change), or
                "lib_component:NAME" (a symbol in the active SchLib,
                selected for you). A board type takes only the default:
                any other is refused (SCOPE_NOT_SUPPORTED).
            filter: Pipe-separated property=value conditions (AND logic)
            items: Several filter+set operations at once (see above).

        Returns:
            "matched", "sheets_processed", and on a schematic "modified"
            (something was written) with "saved" false: the sheet is
            marked modified, not saved; app_save_all writes it.
            On a board "reindexed" and "stale_index": objects the write
            dropped from the board's index, put back or not.
            With items: operations_processed, operations_skipped,
            total_matched and per-item ``results`` with ``matched`` and a
            ``note`` ("no_objects_matched" when nothing matched).

        Example - rename a net on every sheet:
            obj_modify(object_type="eNetLabel", scope="project",
                       filter="Text=OLD_NET", set="Text=NEW_NET")
        Example - edit a pin on any part of a multi-part SchLib symbol:
            obj_modify(object_type="ePin", scope="lib_component:R_0402",
                       filter="Designator=1", set="Name=A")
        Example - put board copper on a net, or take it off (track, arc,
        via, pad, fill, region, polygon; the net must exist, "" = no net):
            obj_modify(object_type="eRegionObject",
                       filter="Layer=TopLayer|Net=GND", set="Net=")
        """
        set = _assignments(set)
        if items is not None:
            shared = {k: v for k, v in (("scope", scope),
                                        ("object_type", object_type),
                                        ("filter", filter), ("set", set)) if v}
            ops = _merge_items(items, shared, frozenset(
                {"scope", "object_type", "filter", "set"}))
            if isinstance(ops, dict):
                return ops
            for op in ops:
                if "set" in op:
                    op["set"] = _assignments(op["set"])
            return await obj_batch_modify(ops)
        if not object_type or not set:
            return {"ok": False, "reason":
                    "obj_modify needs object_type and set, or items"}
        unsupported = _readonly_pcb_modify(object_type, set)
        if unsupported:
            return _modify_preflight_failure([{}], 0, unsupported)
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        set, bad = _set_in_mils(set, object_type)
        if bad:
            return {"ok": False, "success": False, "error": "BAD_SET",
                    "reason": f"{bad}; nothing was written", "matched": 0}
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, matched=0)
        wire = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
            "set": set,
        }
        result = await _send_rule_aware(
            "obj_modify", [object_type], wire,
            lambda: get_bridge().send_command_async("generic.modify_objects", wire))
        hint = BulkHintTracker.record_and_hint("obj_modify")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        if (isinstance(result, dict) and object_type == "ePort"
                and re.search(r"(^|\|)\s*(OverrideDisplayString|HarnessColor)\s*=", set)):
            result["note"] = _PORT_FIELDS_DO_NOT_SAVE
        if (isinstance(result, dict) and object_type in ("eParameter", "eDesignator")
                and re.search(r"(^|\|)\s*GraphicallyLocked\s*=", set)):
            result["note"] = _PARAMETER_LOCK_DOES_NOT_SAVE
        refused = member_refusals(object_type, [a.split("=", 1)[0] for a in set.split("|")])
        if refused and isinstance(result, dict):
            result["not_on_this_type"] = refused
        return result

    @mcp.tool()
    async def obj_create(
        object_type: str = "",
        properties: str = "",
        container: str = "document",
        items: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Create and place a schematic object.

        For several, give ``items``: a list of {object_type, properties,
        container} dicts, created in ONE Altium transaction (one undo
        step); arguments given beside ``items`` apply to every item.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            properties: Pipe-separated property=value assignments, e.g.:
                "Text=MY_NET|Location.X=100|Location.Y=200"
            container: "document" (place on active schematic) or
                      "component" (add to current library component)
            items: Several objects at once (see above).

        Example, three net labels in one call:
            obj_create(object_type="eNetLabel", items=[
                {"properties": "Text=VCC|Location.X=100|Location.Y=200"},
                {"properties": "Text=GND|Location.X=100|Location.Y=400"},
                {"properties": "Text=SCK|Location.X=300|Location.Y=200"}])

        Shapes take their geometry here, in mils and degrees: Radius,
        StartAngle, EndAngle on sch_arc (0 to 360 is a circle) and
        elliptical_arc; SecondaryRadius on elliptical_arc and ellipse
        (Radius is the X radius); Vertices "x1,y1,x2,y2,..." on polyline
        (2 points or more), sch_polygon (3 or more) and bezier (4, 7,
        10 ... points); StartLineShape,
        EndLineShape (None, Arrow, Solid Arrow, Tail, Solid Tail, Circle,
        Square) and LineShapeSize on polyline; FileName, EmbedImage,
        KeepAspect and Corner.X / Corner.Y on image.

        Returns:
            Dictionary confirming creation, and ``properties``: the names
            not written (unknown, or a value the object did not keep).
            With items: created, failed, total, the failures by index,
            and property_problems. Known unsupported properties
            (IsHidden on anything but pins, parameters, designators and
            sheet names; Text on a type without it, such as eParameterSet
            or eWire) reject that item before registration with reason
            UNSUPPORTED_PROPERTY; the other items still run.
        """
        if items is not None:
            shared = {"object_type": object_type, "properties": properties}
            shared = {k: v for k, v in shared.items() if v}
            if container != "document":
                shared["container"] = container
            ops = _merge_items(items, shared, frozenset(
                {"scope", "object_type", "properties", "container"}))
            if isinstance(ops, dict):
                return ops
            return await obj_batch_create(ops)
        if not object_type:
            return {"ok": False, "reason":
                    "obj_create needs object_type, or items"}
        wire = {
            "object_type": object_type,
            "properties": properties,
            "container": container,
        }
        result = await _send_rule_aware(
            "obj_create", [object_type], wire,
            lambda: get_bridge().send_command_async("generic.create_object", wire))
        hint = BulkHintTracker.record_and_hint("obj_create")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def obj_delete(
        object_type: str = "",
        scope: str = "active_doc",
        filter: str = "",
        confirm_delete_all: bool = False,
        items: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Find and delete schematic or PCB objects.

        For several type/filter sets at once, give ``items``: a list of
        {scope, object_type, filter} dicts, run in one round trip; an item
        with an empty filter needs confirm_delete_all, or nothing is sent.
        Arguments given beside ``items`` apply to every item.

        A PCB type deletes from the active board (with a library or sheet
        in front: the only open board, brought forward; in a footprint use
        lib_delete_footprint_primitives). It also
        matches footprint primitives and polygon hatching unless the
        filter says "InComponent=false|InPolygon=false". To take up
        routing use ``pcb_unroute``.

        Args:
            object_type: Altium object type constant (see `obj_query`)
            scope: "active_doc", "project", "doc:PATH", or
                "lib_component:NAME" (a named symbol in the active SchLib).
                A PCB type takes only "active_doc"; any other is refused
                (SCOPE_NOT_SUPPORTED) and nothing is deleted.
            filter: Pipe-separated property=value conditions (AND logic).
                    An empty filter deletes all objects of the type.
            confirm_delete_all: Must be True to delete all objects when filter is empty.
            items: Several deletes at once (see above). Reply:
                operations_processed, total, total_deleted and per-item
                ``results`` with ``deleted``; ``partial:`` notes and
                ``operations_partial`` as for a single delete.

        A filter that is not Name=Value pairs (an Altium query expression
        such as ``OnLayer('TopLayer') Or ...``, or a bare name) is refused,
        and nothing is deleted.

        Returns:
            Dictionary with "matched" count (number deleted). When a
            removal fails part way, ``partial`` is true, ``delete_error``
            says why, and ``matched`` still counts the objects already
            removed. Query before repeating a delete that failed or timed
            out: the first part of it may already have happened.
            A sheet's system parameters (Title, Author, Revision ...) are
            never removed (Altium recreates one with the value * on the
            next load): a filter that meets one leaves it, names it in
            ``kept_system_parameters`` and answers ``success`` false.
            Change or clear one with obj_modify (set Text).
        """
        if items is not None:
            shared = {k: v for k, v in (("scope", scope),
                                        ("object_type", object_type),
                                        ("filter", filter)) if v}
            ops = _merge_items(items, shared, frozenset(
                {"scope", "object_type", "filter"}))
            if isinstance(ops, dict):
                return ops
            return await obj_batch_delete(ops, confirm_delete_all=confirm_delete_all)
        if not object_type:
            return {"ok": False, "reason":
                    "obj_delete needs object_type, or items", "matched": 0}
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        if not filter and not confirm_delete_all:
            return {
                "error": "Safety guard: empty filter would delete ALL objects of type "
                f"'{object_type}'. Provide a filter to select specific objects, "
                "or set confirm_delete_all=True to delete all.",
                "matched": 0,
            }
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, matched=0)
        wire = {
            "scope": wire_scope,
            "object_type": object_type,
            "filter": filter,
        }
        result = await _send_rule_aware(
            "obj_delete", [object_type], wire,
            lambda: get_bridge().send_command_async("generic.delete_objects", wire))
        hint = BulkHintTracker.record_and_hint("obj_delete")
        if hint and isinstance(result, dict):
            result["_hint_bulk"] = hint
        return result

    @mcp.tool()
    async def obj_get_font_spec(
        font_id: int,
    ) -> dict[str, Any]:
        """Get font properties for a given font ID.

        The font an object's FontId names.

        Args:
            font_id: Font ID from an object's FontId property

        Returns:
            Dictionary with font_id, size, rotation, bold, italic, underline,
            strikeout, font_name
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_font_spec",
            {"font_id": str(font_id)},
        )
        return result

    @mcp.tool()
    async def obj_get_font_id(
        size: int,
        font_name: str = "Arial",
        bold: bool = False,
        italic: bool = False,
        rotation: int = 0,
        underline: bool = False,
        strikeout: bool = False,
    ) -> dict[str, Any]:
        """Get or create a font ID for the given font properties.

        Looks up (or creates) an entry in the Altium font table matching the
        specified properties and returns its font ID. Use the returned font_id
        to set an object's FontId property via `obj_modify`: labels, net
        labels, power objects, cross-sheet connectors, parameters,
        designators, sheet names, ports, text frames and notes. A sheet
        entry's or harness entry's label font is TextFontId.

        Args:
            size: Font size in points (e.g., 8, 10, 12)
            font_name: Font family name (default "Arial")
            bold: Whether the font is bold
            italic: Whether the font is italic
            rotation: Text rotation in degrees (0, 90, 180, 270)
            underline: Whether the font is underlined
            strikeout: Whether the font has strikeout

        Returns:
            Dictionary with font_id
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_font_id",
            {
                "size": str(size),
                "font_name": font_name,
                "bold": "true" if bold else "false",
                "italic": "true" if italic else "false",
                "rotation": str(rotation),
                "underline": "true" if underline else "false",
                "strikeout": "true" if strikeout else "false",
            },
        )
        return result

    @mcp.tool()
    async def obj_select(
        object_type: str,
        filter: str = "",
    ) -> dict[str, Any]:
        """Select objects matching a filter on the active document.

        Sets the selection state on matching schematic or PCB objects for
        visual highlighting. Use `obj_deselect_all` to clear. On a board
        it ignores Altium's Selection Filter and searches twice (select,
        then read back): an indexed filter (see `obj_query`) keeps that
        quick. With a library or sheet in front a PCB type acts on the
        only open board.

        Args:
            object_type: Altium object type (schematic or PCB)
            filter: Pipe-separated property=value conditions (AND logic)

        Returns:
            ``{"matched": N, "selected": M, "success": bool}``. ``matched``
            is what the filter picked; ``selected`` is how many of those
            read back as selected afterwards, and ``success`` is false
            with a ``reason`` when that is fewer. A select reports
            nothing about property readability.
        """
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.select_objects",
            {"object_type": object_type, "filter": filter},
        )
        return result

    @mcp.tool()
    async def obj_deselect_all() -> dict[str, Any]:
        """Clear all object selection on the active document.

        Returns:
            ``deselected``; on a board also ``still_selected``, how many
            objects did not clear
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.deselect_all", {})
        return result

    @mcp.tool()
    async def obj_zoom(
        action: str = "fit",
        x: Optional[float] = None,
        y: Optional[float] = None,
        radius: Optional[float] = None,
        name: str = "",
        scale: Optional[float] = None,
        index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Control the viewport zoom level of the focused document.

        Works on a schematic, a schematic library, a board and a footprint
        library; the focused tab decides which editor zooms.

        Args:
            action: "fit" (Fit All Objects, which can cut a sheet's frame
                off), "document" (a schematic's Fit Document: the whole
                sheet with its frame), "board" (the board outline with
                a margin, not parts parked beside it; a schematic fits
                as "fit"),
                "selection" (zoom to selected objects), "point" (zoom
                to x, y) or "object" (centre a named object on a
                schematic sheet, see name)
            x, y: the point for "point", in mils (a footprint's frame in
                a PCB library)
            radius: half the width of the square the view is fitted to
                round the point, mils (default 200)
            name: for "object": a part's designator, a net label, port,
                power port or off-sheet connector name, or a harness
                connector's type; case is ignored. The reply lists every
                match with its box (what Altium outlines when selected)
            scale: for "object": how much of the window the object's box
                fills, percent (default 50)
            index: for "object": which match to show, from 1 (default 1)

        Returns:
            Dictionary confirming the zoom action
        """
        bridge = get_bridge()
        if action == "point":
            if x is None or y is None:
                return {"success": False,
                        "error": 'action "point" needs x and y'}
            params: dict[str, Any] = {"x": str(float(x)), "y": str(float(y))}
            if radius is not None:
                params["radius"] = str(float(radius))
            return await bridge.send_command_async("generic.zoom_to_xy", params)
        if action == "object":
            if not name.strip():
                return {"success": False,
                        "error": 'action "object" needs a name'}
            request = {"name": name.strip()}
            if scale is not None:
                request["scale"] = str(float(scale))
            if index is not None:
                request["index"] = str(int(index))
            return await bridge.send_command_async("generic.zoom_to_object", request)
        result = await bridge.send_command_async(
            "generic.zoom", {"action": action}
        )
        # Fit All Objects in a symbol library leaves no margin: the top pin
        # row sits under the editor's floating toolbar. One Zoom Out step
        # clears it.
        if (action == "fit" and isinstance(result, dict)
                and str(result.get("document_kind") or "").upper() == "SCHLIB"):
            await bridge.send_command_async(
                "generic.run_process",
                {"process": "Sch:Zoom", "params": "Action=ZoomOut"})
            result = {**result, "margin": "zoomed out one step"}
        return result

    @mcp.tool()
    async def sch_reload_document(file_path: str, save: bool = True) -> dict[str, Any]:
        """Save, close and reopen one schematic sheet, then recompile its
        project, so nets and ERC are compiled from the sheet as it is.

        A recompile alone can keep what the sheet no longer holds: a
        deleted net label still naming its net, a changed sub-part still
        compiled as the old one. A harness wiring diagram links its wires
        to pins and splices only when it loads, so it takes the same step.

        Args:
            file_path: The open .SchDoc or .WirDoc.
            save: Write it first; ``saved`` is measured on disk. False
                closes without writing, and a sheet Altium reads as
                modified is refused untouched; an edit Altium did not flag
                is lost.

        Returns:
            ``file_path``, ``saved``, ``closed``, ``reopened`` and
            ``recompile`` (its compile ticks); ``ok`` false with ``stage``
            and ``reason`` at the first step that did not take, the sheet
            left open when it fails before the close.
        """
        return await _reload_sheet(file_path, save)

    async def _reload_sheet(file_path: str, save: bool) -> dict[str, Any]:
        from ..bridge.reopen import save_close_reopen

        path = file_path.strip()
        if not path.lower().endswith((".schdoc", ".wirdoc")):
            return {"ok": False, "reason": "file_path is a .SchDoc or .WirDoc"}
        bridge = get_bridge()
        out = await save_close_reopen(bridge, path, save)
        if not out["ok"]:
            return out
        out["recompile"] = await bridge.send_command_async(
            "project.force_recompile", {}, timeout=120.0)
        return out

    @mcp.tool()
    async def sch_place_comment(text: str, x: float, y: float,
                                document: str = "") -> dict[str, Any]:
        """Post an Altium 365 review comment at a point on a schematic.

        A comment is kept only on a project saved to an Altium 365
        Workspace. On a local project it is placed but stays unsaved, and
        closing the project asks "Save To Workspace" (Yes moves the
        project into the Workspace, No drops the comment). A free sheet
        offers no comment at all. There is no API for comments, so this
        drives the interface: Place > Comment, Jump To Location to the
        point, then the popup's text box and Post. It brings Altium to the
        front and leaves the view zoomed in on the point.

        Args:
            text: The comment.
            x, y: The point on the sheet, in mils.
            document: The schematic's full path. Empty uses the focused
                document, which must be a schematic.

        Returns:
            ``ok``, ``posted``, ``document``, ``x``, ``y`` and ``kept``
            (where the comment is stored); or ``ok: False`` with
            ``reason`` and, when Altium refused, ``altium`` with its
            message. The posted text is not read back: the Comments and
            Tasks panel cannot be read.
        """
        # Here and not with the interface tools, which send no bridge
        # command: this one focuses its document through the bridge first.
        import asyncio
        import os

        from ..bridge.exceptions import AltiumError
        from ..ui import comments, menu, uia
        from .uiauto import _altium_pid

        if not str(text or "").strip():
            return {"ok": False, "reason": "text is empty; Altium posts no empty comment"}
        pid, problem = _altium_pid()
        if problem is not None:
            return problem
        if not uia.available() or not menu.available():
            return {"ok": False, "reason": (
                "placing a comment needs UI Automation, pywin32 and comtypes")}

        bridge = get_bridge()
        if document:
            try:
                await bridge.send_command_async(
                    "application.set_active_document", {"file_path": document})
            except AltiumError as exc:
                # A project's sheet can be listed but not loaded yet; open
                # it as app_set_active_document does.
                if "not loaded" not in str(exc).lower() or not os.path.isfile(document):
                    raise
                await bridge.send_command_async("application.run_process", {
                    "process_name": "WorkspaceManager:OpenObject",
                    "parameters": f"ObjectKind=Document|FileName={document}"})
                await bridge.send_command_async(
                    "application.set_active_document", {"file_path": document})
        active = await bridge.send_command_async(
            "application.get_active_document", {}) or {}
        path = str(active.get("file_path") or "")
        kind = str(active.get("document_kind") or "").upper()
        if kind not in ("SCH", "SCHDOC") and not path.lower().endswith(".schdoc"):
            return {"ok": False, "document": path, "reason": (
                f"the focused document is {kind or 'none'}, not a schematic. "
                f"Pass document= with the sheet's path")}
        if not menu.bring_to_front(pid):
            return {"ok": False, "reason": "could not focus Altium"}

        loop = asyncio.get_running_loop()
        out = await loop.run_in_executor(
            None, lambda: comments.place(pid, float(x), float(y), str(text)))
        out["document"] = path
        return out

    @mcp.tool()
    async def sch_mirror_component(
        designator: str,
        mirrored: bool | None = None,
        doc_path: str = "",
    ) -> dict[str, Any]:
        """Mirror a placed schematic component horizontally.

        Use this rather than writing `IsMirrored` with obj_modify, which
        sets the flag and leaves the drawing unchanged. This reflects the
        primitives as Altium's own mirror does.

        Args:
            designator: component to mirror, e.g. "U1"
            mirrored: True or False for an absolute state; omit to
                toggle. Asking for the state it already has is a no-op,
                not a second reflection.
            doc_path: sheet to act on. Defaults to the focused schematic.

        Every primitive is reflected about the component's X; a kind it
        cannot reflect stays put and is counted in primitives_skipped.

        Returns:
            Dictionary with designator, mirrored (the resulting state),
            primitives_moved, primitives_skipped, and changed.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if doc_path:
            params["doc_path"] = doc_path
        if mirrored is not None:
            params["mirrored"] = "true" if mirrored else "false"
        return await bridge.send_command_async(
            "generic.mirror_component", params
        )

    @mcp.tool()
    async def sch_rename_designators(
        project_path: str,
        changes: list[dict[str, str]],
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Rename designators across a whole project, swaps included, refusing
        any collision before the first write.

        Each rename names a part by its current ``designator`` (with
        ``sheet``, a file name or full path, when copies of a sheet share
        it) or by the ``unique_id`` of any of its parts (obj_query
        ``UniqueId``), and gives ``to``. A part is its sub-parts on one
        sheet with one designator and library reference, so a multi-part
        part is renamed whole. A designator still holding ``?`` ties
        nothing together: each such symbol is a part of its own, named by
        its ``unique_id``, and sub-parts given one ``to`` together (one
        sheet and symbol, no part number twice) become one part. Every
        symbol is written by its own UniqueId. Every sheet is loaded and every part read
        first: a name the batch hands out that another part keeps, a part
        named twice, or one not found refuses the whole batch with nothing
        written. The parts then go through unique temporary names before
        their final ones, so R1 to R2 and R2 to R1 works, and the project
        is read back after each step. Nothing is saved (app_save_all).
        To renumber a whole design, proj_annotate stays the tool.

        Args:
            project_path: The .PrjPcb, a full path.
            changes: ``[{"designator": "R1", "to": "R2"}, ...]``, with
                ``sheet`` when needed, or ``unique_id`` in place of
                ``designator``.
            dry_run: Check and plan only.

        Returns:
            ``ok``, ``changes`` (``sheet``, ``from``, ``to``, ``parts``,
            ``unique_ids``, ``part_ids``),
            ``sheets``, ``components``, ``duplicates_left`` (designators
            parts the batch does not touch still share, as on copied sheets
            not annotated yet); when written, ``verified`` and per step
            ``temporary`` and ``final`` with what was read back. A step
            that did not read back as planned stops with ``stage`` and
            ``now`` (each changed part's designators as the project holds
            them), so nothing is left unreported.
        """
        import ntpath
        import os
        import secrets

        if not os.path.isabs(project_path) or not project_path.lower().endswith(
                (".prjpcb", ".prjpcbm")):
            return {"ok": False, "reason": "project_path is the full path of a .PrjPcb"}
        def field(change: Any, key: str) -> str:
            return str(change.get(key) or "").strip() if isinstance(change, dict) else ""

        asked = [(field(c, "unique_id"), field(c, "designator"), field(c, "sheet"),
                  field(c, "to")) for c in (changes if isinstance(changes, list) else [])]
        if not asked:
            return {"ok": False, "reason": "changes is a list of {designator or "
                    "unique_id, to}"}
        for n, (uid, des, _sheet, to) in enumerate(asked):
            if not to or bool(uid) == bool(des):
                return {"ok": False, "reason": f"changes[{n}] needs ``to`` and exactly one "
                        "of designator or unique_id"}
            if set(des + to) & set("|;~=\r\n"):
                return {"ok": False, "reason": f"changes[{n}] holds | ; ~ = or a line "
                        "break, which the batch format cannot carry"}

        bridge = get_bridge()
        loaded = await bridge.send_command_async(
            "project.load_project_sheets", {"project_path": project_path}, timeout=300.0)
        total = loaded.get("total_sheets") if isinstance(loaded, dict) else None
        if not isinstance(total, int) or total < 1 or (loaded.get("failed") or []):
            return {"ok": False, "reason": "not every sheet of the project loaded",
                    "load": loaded}

        Key = tuple[str, str, str]

        async def read() -> dict[Key, dict[str, Any]]:
            """(sheet, designator, library reference), folded -> the part."""
            reply = await bridge.send_command_async("generic.query_objects", {
                "scope": "project:" + project_path, "object_type": "eSchComponent",
                "filter": "", "properties": "UniqueId,Designator,LibReference,CurrentPartID"},
                timeout=300.0)
            rows = reply.get("objects") if isinstance(reply, dict) else None
            if not isinstance(rows, list) or reply.get("sheets_processed") != total:
                raise RuntimeError("the parts of every sheet could not be read: "
                                   + str(reply)[:300])
            parts: dict[Key, dict[str, Any]] = {}
            for row in rows:
                doc = str(row.get("_doc") or "")
                name = str(row.get("Designator") or "").strip()
                lib = str(row.get("LibReference") or "")
                uid = str(row.get("UniqueId") or "").upper()
                # A designator that still holds "?" is not annotated: it ties
                # no symbols together, so each such symbol is a part of its
                # own (two "U?" sub-parts may be of two different chips).
                shown = name.upper() + ("#" + uid if "?" in name else "")
                part = parts.setdefault((doc.upper(), shown, lib.upper()), {
                    "doc": doc, "name": name, "lib": lib, "uids": [], "part_ids": []})
                part["uids"].append(uid)
                part["part_ids"].append(str(row.get("CurrentPartID") or ""))
            return parts

        def key_for(doc: str, name: str, lib: str, uids: list[str]) -> Key:
            return (doc.upper(), name.upper() + ("#" + uids[0] if "?" in name else ""),
                    lib.upper())

        try:
            parts = await read()
        except RuntimeError as exc:
            return {"ok": False, "reason": str(exc)}

        def sheet_of(key: Key) -> str:
            return ntpath.basename(parts[key]["doc"])

        wanted: dict[Key, str] = {}
        for uid, des, sheet, to in asked:
            if uid:
                found = [k for k, p in parts.items() if uid.upper() in p["uids"]]
                label = f"UniqueId {uid}"
            else:
                found = [k for k, p in parts.items() if p["name"].upper() == des.upper()
                         and (not sheet or sheet.upper() in (p["doc"].upper(),
                                                             sheet_of(k).upper()))]
                label = des + (f" on {sheet}" if sheet else "")
            if len(found) != 1:
                how = ("name each by its unique_id" if "?" in des
                       else "add its sheet")
                return {"ok": False, "reason": (f"{label} names {len(found)} parts; "
                        + how) if found else f"no part is {label}",
                        "sheets": sorted(sheet_of(k) for k in found),
                        "unique_ids": sorted(u for k in found for u in parts[k]["uids"])}
            key = found[0]
            ids = parts[key]["part_ids"]
            if len(set(ids)) != len(ids):
                return {"ok": False, "reason": f"{label} is more than one part on "
                        f"{sheet_of(key)} (part {', '.join(ids)}): annotate first"}
            if key in wanted:
                return {"ok": False, "reason": f"{label} is renamed twice"}
            wanted[key] = to

        final = {k: wanted.get(k, p["name"]) for k, p in parts.items()}
        owners_after: dict[str, list[Key]] = {}
        for key, name in final.items():
            owners_after.setdefault(name.upper(), []).append(key)
        # A name the batch hands out must end on one part. Duplicates it does
        # not touch (copied sheets not yet annotated) are reported, not refused.
        def one_package(holders: list[Key]) -> bool:
            """Sub-parts that end with one name, at least one of them given
            it by the batch, on one sheet, of one symbol and with no part
            number twice: one chip (a sub-part joining an annotated one
            included)."""
            ids = [i for k in holders for i in parts[k]["part_ids"]]
            return (any(k in wanted for k in holders)
                    and len({(k[0], k[2]) for k in holders}) == 1
                    and len(set(ids)) == len(ids))

        for key, to in wanted.items():
            holders = owners_after[to.upper()]
            if len(holders) > 1 and not one_package(holders):
                return {"ok": False, "reason": f"{to} would name {len(holders)} parts",
                        "designator": to,
                        "on": sorted(f"{parts[k]['name']} on {sheet_of(k)}" for k in holders)}
        duplicates = sorted(n for n, keys in owners_after.items()
                            if len(keys) > 1 and not one_package(keys))

        changed = [k for k, to in wanted.items() if to != parts[k]["name"]]
        plan = {"ok": True, "dry_run": dry_run, "sheets": total,
                "components": len(parts), "duplicates_left": duplicates,
                "changes": [{"sheet": sheet_of(k), "from": parts[k]["name"],
                             "to": wanted[k], "parts": len(parts[k]["uids"]),
                             "unique_ids": parts[k]["uids"],
                             "part_ids": parts[k]["part_ids"]}
                            for k in changed]}
        if dry_run or not changed:
            return plan

        taken = set(owners_after) | {p["name"].upper() for p in parts.values()}
        temporary: dict[Key, str] = {}
        for key in changed:
            name = "TMP" + secrets.token_hex(4).upper()
            while name.upper() in taken:
                name = "TMP" + secrets.token_hex(4).upper()
            taken.add(name.upper())
            temporary[key] = name

        async def step(old: dict[Key, str], new: dict[Key, str]) -> dict[str, Any]:
            """Rename each changed part from old to new, then read back.

            Each symbol is written by its own UniqueId on its sheet, so a
            rename reaches exactly the symbols of the part it was asked
            for, never another part that shares its name and symbol."""
            ops = "~~".join(
                f"scope=doc:{parts[k]['doc']};object_type=eSchComponent;"
                f"filter=UniqueId={uid}|Designator={old[k]}|LibReference={parts[k]['lib']};"
                f"set=Designator={new[k]}"
                for k in changed for uid in dict.fromkeys(parts[k]["uids"]))
            reply: Any = None
            try:
                reply = await bridge.send_command_async(
                    "generic.batch_modify", {"operations": ops}, timeout=300.0)
            except Exception as exc:  # the write may have landed; the read says
                reply = {"error": str(exc)}
            after = await read()
            expected: dict[Key, list[str]] = {}
            for key, p in parts.items():
                want = new[key] if key in new else p["name"]
                expected.setdefault(key_for(p["doc"], want, p["lib"], p["uids"]),
                                    []).extend(p["uids"])
            good = len(after) == len(expected) and all(
                k in after and sorted(after[k]["uids"]) == sorted(uids)
                for k, uids in expected.items())
            now: dict[str, list[str]] = {}
            for key, p in parts.items():
                if key in new:
                    label = p["name"] + (f" ({p['uids'][0]})" if "?" in p["name"] else "")
                    now[f"{label} on {sheet_of(key)}"] = sorted(
                        q["name"] for q in after.values() if set(q["uids"]) & set(p["uids"]))
            return {"verified": good, "now": now, "reply": reply}

        original = {k: parts[k]["name"] for k in changed}
        try:
            first = await step(original, temporary)
            if not first["verified"]:
                return {**plan, "ok": False, "stage": "temporary", "temporary": first}
            second = await step(temporary, {k: wanted[k] for k in changed})
        except RuntimeError as exc:
            return {**plan, "ok": False, "stage": "read back", "reason": str(exc),
                    "temporary_names": {f"{parts[k]['name']} on {sheet_of(k)}": t
                                        for k, t in temporary.items()}}
        out = {**plan, "ok": second["verified"], "verified": second["verified"],
               "temporary": first, "final": second, "saved": False}
        if not second["verified"]:
            out["stage"] = "final"
        return out

    @mcp.tool()
    async def obj_batch_modify(
        operations: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Apply many filter+set operations in ONE call (obj_modify items).

        What ``obj_modify(items=[...])`` runs, kept under this name for
        callers that use it.

        No rollback: ops that ran before a failure stay applied. After a
        designator batch, check the netlist: duplicate designators merge
        nets silently. proj_annotate renumbers without duplicates.

        Args:
            operations: List of operation dicts, each with:
                - scope: "active_doc" (default), "project",
                  "doc:C:\\path\\to\\file.SchDoc", or "lib_component:NAME"
                  (a symbol in the active SchLib; ops may name different
                  symbols).
                - object_type: e.g. "ePin", "eParameter", "eSchComponent",
                  or a PCB type such as "eTrackObject" (active board,
                  scope "active_doc" only).
                - filter: Pipe-separated conditions, e.g. "Name=VDD". A
                  value may contain ';' (Vertices=1,1;2,2).
                - set: Pipe-separated assignments, e.g.
                  "Location.X=300|Location.Y=-100|Orientation=2". A value
                  may contain ';' but not '|'. Board lengths as in
                  obj_modify: mils, or mm with _mm (Y_mm=44.5).

        Returns:
            operations_processed, operations_skipped, total_matched, and
            per-op ``results`` with ``matched`` and a ``note``
            ("no_objects_matched" when nothing matched).

        Example op: ``{"scope": "lib_component:R_0402", "object_type":
        "ePin", "filter": "Designator=1", "set": "Name=A"}``.
        """
        # Operations use the '~~' batch framing shared with obj_batch_delete.
        # The old framing joined operations with '|' -- the SAME character
        # that separates conditions inside `filter` and assignments inside
        # `set`. Any op with a two-condition filter or a two-property set was
        # torn into fragments on the Altium side and the fragments after the
        # first were dropped without a trace (observed: 4 eSchComponent ops
        # followed by 8 eNetLabel ops reported operations_processed=4).
        # '~~' cannot occur in an Altium name, filter, or property string.
        # set goes LAST and the script reads everything after ';set=', so a
        # value may hold ';' (Text=first;second). filter is read from
        # ';filter=' up to ';set=', so it may hold ';' too (Vertices=
        # x1,y1;x2,y2) but not ';set='. scope and object_type cannot, and
        # nothing can hold '~~'; same refusal as obj_batch_delete.
        op_strings = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, operations_processed=0)
            obj_type = op.get("object_type", "")
            filt = op.get("filter", "")
            set_str = op.get("set", "")
            for field, value, delims in (("scope", scope, (";", "~~")),
                                         ("object_type", obj_type, (";", "~~")),
                                         ("filter", filt, (";set=", "~~")),
                                         ("set", set_str, ("~~",))):
                hit = [d for d in delims if d in str(value).lower()]
                if hit:
                    return {"ok": False, "reason":
                            f"operations[{i}].{field} contains '{hit[0]}', a "
                            "batch delimiter the wire format cannot carry "
                            "there; nothing was sent",
                            "operations_processed": 0}
            if not obj_type or not set_str:
                # Skipped, it vanished from the batch without a trace.
                return {"ok": False, "reason":
                        f"operations[{i}] needs object_type and set; "
                        "nothing was sent", "operations_processed": 0}
            unsupported = _readonly_pcb_modify(obj_type, set_str)
            if unsupported:
                return _modify_preflight_failure(operations, i, unsupported)
            bad = filter_problem(filt)
            if bad:
                return bad_filter(bad, operations_processed=0)
            set_str, bad = _set_in_mils(set_str, obj_type)
            if bad:
                return {"ok": False, "error": "BAD_SET", "reason":
                        f"operations[{i}].set: {bad}; nothing was sent",
                        "operations_processed": 0}
            op_strings.append(
                f"scope={scope};object_type={obj_type};"
                f"filter={filt};set={set_str}"
            )

        if not op_strings:
            return {"error": "No valid operations provided", "operations_processed": 0}

        wire = {"operations": "~~".join(op_strings)}
        return await _send_rule_aware(
            "obj_batch_modify", [str(op.get("object_type", "")) for op in operations], wire,
            lambda: get_bridge().send_command_async("generic.batch_modify", wire))

    @mcp.tool()
    async def obj_run_process(
        process_name: str,
        parameters: str = "",
        launcher: bool = False,
    ) -> dict[str, Any]:
        """Run an Altium process command via the generic primitive layer.

        Wraps any Altium RunProcess call with structured pipe-separated parameters.

        Args:
            process_name: The Altium process identifier (e.g., "Sch:Compile",
                "WorkspaceManager:OpenObject", "PCB:Zoom")
            parameters: Optional pipe-separated key=value parameter pairs, e.g.:
                "ObjectKind=Document|FileName=C:\\path\\to\\file.SchDoc"
                PCB:AutoRoute, Altium's own autorouter, is refused
                (AUTOROUTER_NOT_ALLOWED) unless the user has set "Altium
                autorouter" to Allowed on the Config tab: route with
                pcb_route_brief and pcb_route_round.
            launcher: True sends it through Altium's command launcher
                instead, with the view in front as its context and the
                parameters as one text (the reply names that view's
                document). The same refusals apply.

        Returns:
            Dictionary with execution result. Success means the process
            was dispatched: Altium accepts an unknown process silently,
            so read the design back to see what it did.
        """
        refusal = refuse_process(process_name)
        if refusal is not None:
            return {"success": False, "error": "REFUSED_BY_POLICY",
                    "reason": refusal, "process": process_name}
        refusal = refuse_altium_autorouter(process_name)
        if refusal is not None:
            return {"success": False, "error": "AUTOROUTER_NOT_ALLOWED",
                    "reason": refusal, "process": process_name}

        bridge = get_bridge()
        if launcher:
            result = await bridge.send_command_async(
                "generic.launch_command",
                {"command": process_name, "parameters": parameters},
            )
        else:
            result = await bridge.send_command_async(
                "generic.run_process",
                {
                    "process": process_name,
                    "params": parameters,
                },
            )
        if isinstance(result, dict):
            out = {"success": True, **result}
        elif result:
            out = {"success": True, "data": result}
        else:
            out = {"success": True, "process": process_name}
        try:
            from ..ui.altium_processes import unlisted
            out.update(unlisted(process_name) or {})
        except Exception:                       # noqa: BLE001 - a hint only
            pass
        return out

    @mcp.tool()
    async def proj_run_erc(limit: int = 100,
                           include_suppressed: bool = False) -> dict[str, Any]:
        """Run Electrical Rules Check on the focused project.

        Compiles the project first (required), runs ERC, and returns
        what it found, the same list ``proj_get_erc_violations`` reads:
        what Altium reports. A violation a No ERC marker covers, or of a
        type set to No Report, is left out and counted in
        ``suppressed_count`` / ``not_reported_count``.

        Args:
            limit: How many violations to return; 0 returns all of them.
            include_suppressed: list those too, each with ``suppressed``
                and ``level``.

        Returns:
            ``violation_count`` and ``violations``: each with its kind,
            document, detail and the related objects, whose cross-probe
            string names the exact pin or net. ``truncated`` is true when
            the list stops short of ``violation_count``; read the rest
            with ``proj_get_erc_violations(offset=next_offset)``.
        """
        bridge = get_bridge()
        params = {"limit": str(max(0, int(limit))),
                  "include_suppressed": "true" if include_suppressed else "false"}
        result = await bridge.send_command_async("generic.run_erc", params)
        # A script from before 2026.10.21 answers the run with a message
        # only; read the list it left behind instead of returning nothing.
        if isinstance(result, dict) and "violation_count" not in result:
            result = await bridge.send_command_async(
                "generic.get_erc_violations", params)
        return _mark_erc_page(result)

    @mcp.tool()
    async def sch_set_components_parameters(
        stamps: list[dict[str, str]],
        sheet_path: str = "",
    ) -> dict[str, Any]:
        """Bulk-update parameters on placed schematic components, in one
        call and one undo group. The follow-up to the parameter audits.

        Args:
            stamps: One dict per component: ``designator`` plus any
                parameter key/values, e.g. ``{"designator": "R1",
                "Value": "10k", "MPN": "..."}``. A parameter the part
                lacks is created, hidden, at the part. ``Value`` writes
                the part's Comment and also a Value parameter the part
                already has; ``Description`` writes the part's own
                description (as a parameter Altium dropped it on reload).
            sheet_path: Optional SchDoc path; default the focused one.

        Returns:
            ``{updated, failed, total}``; ``failed`` counts stamps that
            could not be applied (designator not found and the like).
            A ``Footprint`` key repoints the part's footprint model;
            ``footprints_applied`` counts the ones that read back the
            new name and ``footprints_not_applied`` lists designators
            whose part has no footprint model or did not take it.
        """
        # Encode the list-of-dicts into the Pascal handler's expected
        # wire format: stamps separated by `~~`, fields within a stamp
        # separated by `;`, key=value pairs.
        if not stamps:
            return {"ok": False, "reason": "stamps list is empty"}
        encoded_stamps = []
        for stamp in stamps:
            if "designator" not in stamp:
                return {"ok": False,
                        "reason": f"stamp missing 'designator': {stamp}"}
            # The designator was interpolated RAW here while every other
            # value was escaped, so the one field guaranteed to come
            # from the caller was the one that could reshape the
            # payload. Both go through the shared sanitiser now; the
            # local copy also collapsed "~~" differently from
            # library.py, so identical input produced different output
            # depending on which tool sent it.
            fields = [f"designator={payload_safe(stamp['designator'])}"]
            for key, val in stamp.items():
                if key == "designator":
                    continue
                fields.append(f"{key}={payload_safe(val)}")
            encoded_stamps.append(";".join(fields))
        params: dict[str, str] = {"stamps": "~~".join(encoded_stamps)}
        if sheet_path:
            params["sheet_path"] = sheet_path
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_sch_components_parameters", params, timeout=60.0)

    @mcp.tool()
    async def proj_get_erc_violations(
        limit: int = 100,
        offset: int = 0,
        include_suppressed: bool = False,
    ) -> dict[str, Any]:
        """Return the ERC violation list produced by the last
        ``proj_run_erc()`` invocation.

        A cheap re-read; ``proj_run_erc()`` does the slow check. Each
        violation lists its ``related_objects`` (``kind``, ``document``
        and the ``cross_probe`` string Altium uses to find that exact
        pin or net). Act only on a named object: a NoERC marker placed by
        guesswork hides a real disconnection. ``related_object_count``
        tells a violation with no objects from one whose objects could
        not be read.

        Args:
            limit: How many violations to return; 0 returns all of them.
            offset: Index of the first violation, to page through a long
                list without running ERC again.
            include_suppressed: also list violations a No ERC marker
                covers or whose type is set to No Report; left out and
                only counted by default, as Altium's Messages panel does.

        Returns:
            ``{"violation_count", "offset", "returned", "truncated",
            "next_offset" (when truncated), "violations": [{"index",
            "description", "detail", "related_object_count",
            "related_objects": [{"kind", "document", "cross_probe"}]}]}``
        """
        bridge = get_bridge()
        params = {"limit": str(max(0, int(limit))),
                  "offset": str(max(0, int(offset))),
                  "include_suppressed": "true" if include_suppressed else "false"}
        result = await bridge.send_command_async(
            "generic.get_erc_violations", params)
        return _mark_erc_page(result)

    @mcp.tool()
    async def obj_highlight_net(
        net_name: str,
        clear_existing: bool = True,
        context: str = "",
    ) -> dict[str, Any]:
        """Highlight a net by name in the focused schematic or PCB document.

        On a board it sets the net's IsHighlighted. On a schematic it
        SELECTS the matching net labels, power ports, ports and sheet
        entries on the active sheet, replacing the selection. It follows
        the focused document; ``context`` forces "pcb" or "schematic".

        Args:
            net_name: Exact net name to highlight (e.g., "VCC", "GND",
                "NET_D0"). Returns NOT_FOUND if the net doesn't exist
                on the PCB, or `highlighted=0` on schematic if no
                primitive carries that net name on the active sheet
                (check other sheets).
            clear_existing: Clear existing highlights first (default True).
            context: Empty (default, follow the focused document),
                "schematic", or "pcb".

        Returns:
            Dict with success, net, context ("pcb" or "schematic"), and
            `highlighted` (count of matches, 1 for PCB, N for sch).
        """
        bridge = get_bridge()
        params = {
            "net_name": net_name,
            "clear_existing": "true" if clear_existing else "false",
        }
        if context:
            params["context"] = context
        result = await bridge.send_command_async(
            "generic.highlight_net",
            params,
        )
        return result

    @mcp.tool()
    async def obj_crossref_net(net_name: str) -> dict[str, Any]:
        """Compare the schematic vs PCB membership of a named net.

        The schematic's pins and the board's pads on the net, and the
        difference both ways: ``pcb_only`` pins are connections an Update
        PCB from Schematic would remove.

        Args:
            net_name: Exact net name as it appears in the schematic
                (case-sensitive).

        Returns:
            Dict with:
              - net_name
              - sch_pin_count, pcb_pin_count
              - matched (count of pins present on both sides)
              - sch_only_count, pcb_only_count
              - in_sync (True only when every pin's pads are on the net
                and no other pad is, AND the net exists on at least one
                side; a footprint's pin map says which pads a pin has)
              - sch_pins[], pcb_pins[], each entry is
                "Designator.PinNumber"
              - sch_only[] (missing from the board; "D7.A (pad D7.2)"
                where a pin map puts it on another pad), pcb_only[] (on
                the board only)
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.crossref_net", {"net_name": net_name}
        )

    @mcp.tool()
    async def obj_clear_highlights() -> dict[str, Any]:
        """Clear all net highlights in the active schematic or PCB document.

        On a schematic a highlight is a selection, so the whole sheet is
        deselected (no count is reported).

        Returns:
            Dictionary confirming highlights were cleared
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.clear_highlights", {})
        return result

    @mcp.tool()
    async def proj_add_sheet(
        name: str = "NewSheet",
        project_path: str = "",
    ) -> dict[str, Any]:
        """Create a new schematic sheet and add it to a project.

        The sheet is created in the same directory as the project file.
        Refused (FILE_EXISTS) when a file of that name is already there,
        as one removed with proj_delete_sheet is: it would open with its
        old drawing. Refused (NO_PROJECT) when no project is named and
        the focused document belongs to none, as a library opened on its
        own does.

        Args:
            name: Name for the new sheet (without .SchDoc extension).
                  Default "NewSheet".
            project_path: The open project to add it to; empty means the
                focused project.

        Returns:
            ``path``, ``project_path``, ``saved``, ``added_to_project``
            (read back from the project's document list) and
            ``project_saved``; ``success`` only when saved and added.
        """
        bridge = get_bridge()
        params = {"name": name}
        if project_path:
            params["project_path"] = project_path
        result = await bridge.send_command_async("generic.add_sheet", params)
        return result

    @mcp.tool()
    @bulk_items_by(removals_together(
        "generic.delete_sheet",
        lambda a: {"file_path": a["file_path"]} if a.get("file_path") else None))
    async def proj_delete_sheet(
        file_path: str,
    ) -> dict[str, Any]:
        """Remove a schematic sheet from the focused project.

        Safety check: refuses to remove the last remaining schematic sheet.
        The file is removed from the project but not deleted from disk, and
        closed unless it has unsaved edits. The project file is saved and
        read back, and Altium writes it fresh when its save left the
        sheet in it, as proj_remove_document does.

        Args:
            file_path: Full path to the .SchDoc file to remove

        Returns:
            ``removed``, ``project_saved`` and ``in_project_file`` (the
            file on disk still lists it); ``success`` only when it does not.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.delete_sheet",
            {"file_path": file_path},
        )
        from ..prjpcb import finish_removal
        return await finish_removal(bridge, result)

    @mcp.tool()
    async def obj_switch_view(
        mode: str = "3d",
        camera: str = "",
        fit: bool = False,
        footprint_name: str = "",
        views: str = "",
    ) -> dict[str, Any]:
        """Switch the focused board or footprint library (.PcbLib)
        between 2D and 3D view.

        Args:
            mode: "3d" or "2d" (default "3d").
            camera: 3D only, where the view ends: "top", "iso"
                (tilted), "bottom", "front", "back", "left" or "right";
                empty keeps the current camera.
            fit: frame everything (in 3D from above, one step out).
            views: 3D only, cameras to turn through first, each held a
                moment, e.g. "iso,bottom,front" to show a model from
                several sides.
            footprint_name: in a .PcbLib, the footprint to show; without
                it the editor shows whichever footprint is current. With
                another document in front, the only open .PcbLib is
                brought forward first.

        Returns:
            Dictionary confirming the view switch
        """
        params: dict[str, Any] = {"mode": mode}
        if camera:
            params["camera"] = camera
        if fit:
            params["fit"] = "true"
        if footprint_name:
            params["footprint_name"] = footprint_name
        if views:
            params["views"] = views
        bridge = get_bridge()
        if footprint_name:
            # The footprint lives in a PcbLib: with the symbol library in
            # front the call was refused, so a part drawn footprint-first
            # could not be shown after its symbol.
            from .library import _focus_document, _only_open_pcblib
            await _focus_document(bridge, await _only_open_pcblib(bridge))
        if not (fit and mode.lower() == "3d"):
            return await bridge.send_command_async("generic.switch_view", params)
        # 3D fit in three steps: into 3D from above, the fit with the 3D
        # cursor on the part, then the turns.
        first = {k: v for k, v in params.items() if k not in ("fit", "views")}
        first["camera"] = "top"
        result = await bridge.send_command_async("generic.switch_view", first)
        await asyncio.sleep(0.3)
        if _cursor_to_view_centre():
            await asyncio.sleep(0.4)
        # Zoom All, then one step out so the turns stay in the view; no
        # camera move between the cursor and the fit, which would carry
        # the cursor off the part again.
        for action in ("All", "Out"):
            await bridge.send_command_async(
                "generic.run_process", {"process": "PCB:Zoom", "params": f"Action={action}"})
            await asyncio.sleep(0.3)
        last = {k: v for k, v in params.items() if k in ("mode", "camera", "views")}
        if len(last) > 1:
            result = await bridge.send_command_async("generic.switch_view", last)
        if isinstance(result, dict):
            result = {**result, "fit": True, "camera": camera, "views": views}
        return result

    @mcp.tool()
    async def obj_refresh_document() -> dict[str, Any]:
        """Force a redraw/refresh of the current document.


        Returns:
            Dictionary confirming the refresh
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.refresh_document", {})
        return result

    @mcp.tool()
    async def proj_get_unconnected_pins(project_path: str = "") -> dict[str, Any]:
        """Find unconnected/floating pins in a project.

        Compiles the project first. A pin is floating when it has no net,
        a '?' net, or a net of its own that nothing names (no label, port,
        power port, sheet entry or off-sheet connector). Refused
        (NO_PROJECT_SHEETS) when the project has no schematic sheets, as
        happens when a library is in front and no project_path is given.

        Args:
            project_path: The .PrjPcb. Default: the focused project.

        Returns:
            "count", "project", "sheets_examined" and "unconnected_pins",
            each with designator, pin_number, pin_name and sheet path.
        """
        params = {"project_path": project_path} if project_path else {}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_unconnected_pins", params, timeout=60.0
        )
        return result

    @mcp.tool()
    async def sch_save_copy_as(
        target_path: str,
        source_path: str = "",
        overwrite: bool = False,
        add_to_project: str = "",
    ) -> dict[str, Any]:
        """Write an open schematic sheet to another path, as File > Save
        Copy As.

        The copy holds the sheet as it is in Altium, unsaved edits
        included; the open sheet keeps its path, project and modified
        state. Altium writes the file. Refused: a target open in Altium,
        a folder that does not exist, an existing target unless
        ``overwrite``.

        Args:
            target_path: Full path of the .SchDoc to write.
            source_path: The open sheet to copy. Default: the schematic
                in front.
            overwrite: Replace a target that exists.
            add_to_project: A .PrjPcb to add the copy to. Empty adds it
                to none.

        Returns:
            {"source", "target", "target_existed", "written",
            "source_modified"}, with ``added_to_project`` when asked.
            ``written`` is read from the target's file time.
        """
        if not target_path.lower().endswith(".schdoc"):
            return {"ok": False, "written": False,
                    "reason": "target_path is a .SchDoc; nothing was written"}
        params: dict[str, Any] = {"target_path": target_path}
        if source_path:
            params["source_path"] = source_path
        if overwrite:
            params["overwrite"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.sch_save_copy_as", params)
        if add_to_project and isinstance(result, dict) and result.get("written"):
            added = await bridge.send_command_async(
                "project.add_document",
                {"document_path": target_path, "project_path": add_to_project})
            result["added_to_project"] = added
        return result

    @mcp.tool()
    async def sch_stub_pins(
        stub_length_mils: float = 100,
        only_designators: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Draw a short wire stub + net label on every unconnected schematic pin.

        Each floating pin (as `proj_get_unconnected_pins` finds them) gets
        a wire out from its end and a net label "<designator>_<pin_number>",
        so ERC reports it as a named single-pin net.

        Args:
            stub_length_mils: Length of each stub wire in mils (default 100)
            only_designators: If given, only stub pins on these components

        Returns:
            Dictionary with "stubbed" and "failed" counts, plus the pin list
            that was acted on
        """
        bridge = get_bridge()
        floating = await bridge.send_command_async(
            "generic.get_unconnected_pins", {}, timeout=60.0
        )
        pins = floating.get("unconnected_pins", []) if isinstance(floating, dict) else []
        if only_designators:
            wanted = {d.upper() for d in only_designators}
            pins = [p for p in pins if str(p.get("designator", "")).upper() in wanted]
        if not pins:
            return {"stubbed": 0, "failed": 0, "pins": [], "note": "no unconnected pins found"}

        records = []
        for p in pins:
            desig = str(p.get("designator", "")).strip()
            pin_num = str(p.get("pin_number", "")).strip()
            if not desig or not pin_num:
                continue
            label = f"{desig}_{pin_num}"
            records.append(f"{desig},{pin_num},{label}")

        result = await bridge.send_command_async(
            "generic.stub_pins",
            {"pins": "|".join(records), "stub_length_mils": _mils(stub_length_mils)},
            timeout=120.0,
        )
        if isinstance(result, dict):
            result["pins"] = records
        return result

    @mcp.tool()
    async def sch_place_rectangle(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        solid: bool = False,
        line_width: int = 1,
    ) -> dict[str, Any]:
        """Place a rectangle shape on the active schematic (decorative only).

        Args:
            x1, y1, x2, y2: Opposite corners in mils
            solid: Fill the rectangle (default False = outline only)
            line_width: 1 (small), 2 (medium), 3 (large)

        Returns:
            Dictionary confirming rectangle placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_rectangle",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "solid": "true" if solid else "false",
                "line_width": str(line_width),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_group_box(
        title: str = "",
        designators: Optional[list[str]] = None,
        x1: Optional[float] = None,
        y1: Optional[float] = None,
        x2: Optional[float] = None,
        y2: Optional[float] = None,
        padding_mils: float = 250.0,
        title_headroom_mils: float = 250.0,
        line_style: str = "",
        line_width: Optional[int] = None,
        color: Optional[int] = None,
        title_font_id: Optional[int] = None,
        match_sheet: bool = True,
        document_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Place a labeled outline box around a schematic circuit group.

        Supply either ``designators`` (auto-sizes around those parts, their
        visible labels, and attached wire stubs / power ports / net labels)
        or explicit ``x1, y1, x2, y2`` corners in mils. When ``match_sheet``
        is True, inherits ``LineStyle``, ``LineWidth``, ``Color``, and the
        top-left title ``FontId`` from existing group boxes on the sheet
        (defaulting to a black dashed outline).

        Args:
            title: Optional heading placed in the top-left corner inside the box.
            designators: Component designators to enclose (e.g. ``["R1", "C1"]``).
            x1, y1, x2, y2: Explicit opposite corners in mils (alternative to
                ``designators``).
            padding_mils: Margin around enclosed objects on all sides (mils).
            title_headroom_mils: Extra top margin when ``title`` is non-empty.
            line_style: ``""`` (match sheet or ``"dashed"``), ``"solid"``,
                ``"dashed"``, ``"dotted"``, or ``"dash_dot"``.
            line_width: Size code 1 (small), 2 (medium), or 3 (large); None
                matches the sheet or defaults to 1.
            color: BGR color int; None matches the sheet or defaults to 0 (black).
            title_font_id: Font ID for ``title``; None matches existing group
                headers or defaults to 1.
            match_sheet: Reuse existing sheet group-box style when True.
            document_path: Optional .SchDoc path to focus before placing.

        Returns:
            ``success``, ``bbox`` (``x1, y1, x2, y2, width, height``), ``title``,
            ``style``, ``designators_found``, ``not_found``,
            ``overlaps_existing_boxes``, and ``create_result``.
        """
        from eda_agent.design.group_box import (
            LINE_STYLE_MAP,
            LINE_STYLE_NAMES,
            build_group_box_create_ops,
            compute_group_bounds,
            extract_group_boxes,
            find_box_overlaps,
            infer_sheet_box_style,
        )

        style_key = line_style.strip().lower()
        if style_key and style_key not in LINE_STYLE_MAP:
            return {
                "success": False,
                "error": (
                    f"line_style must be one of {sorted(LINE_STYLE_MAP)} or empty, "
                    f"got {line_style!r}"
                ),
            }
        if line_width is not None and int(line_width) not in (1, 2, 3):
            return {
                "success": False,
                "error": "line_width must be 1 (small), 2 (medium), or 3 (large)",
            }

        has_explicit = any(v is not None for v in (x1, y1, x2, y2))
        if has_explicit and any(v is None for v in (x1, y1, x2, y2)):
            return {
                "success": False,
                "error": "Provide all four of x1, y1, x2, y2 when sizing explicitly",
            }
        if not has_explicit and not designators:
            return {
                "success": False,
                "error": "Provide either designators or explicit x1, y1, x2, y2",
            }

        bridge = get_bridge()
        focus_err = await _focus_sheet(bridge, document_path)
        if focus_err is not None:
            return focus_err

        async def _q(obj_type: str, props: str) -> list[dict[str, Any]]:
            res = await bridge.send_command_async(
                "generic.query_objects",
                {
                    "object_type": obj_type,
                    "properties": props,
                    "scope": "active_doc",
                    "filter": "",
                },
            )
            if isinstance(res, list):
                return [r for r in res if isinstance(r, dict)]
            if isinstance(res, dict):
                objs = res.get("objects", [])
                if isinstance(objs, list):
                    return [r for r in objs if isinstance(r, dict)]
            return []

        rect_rows = await _q(
            "eRectangle",
            "Location.X,Location.Y,Corner.X,Corner.Y,LineStyle,LineWidth,Color,IsSolid",
        )
        label_rows = await _q("eLabel", "Text,Location.X,Location.Y,FontId,Color")
        existing_boxes = extract_group_boxes(rect_rows, label_rows)

        found_designators: list[str] = []
        not_found: list[str] = []
        if has_explicit:
            assert x1 is not None and y1 is not None and x2 is not None and y2 is not None
            bx1, bx2 = (min(float(x1), float(x2)), max(float(x1), float(x2)))
            by1, by2 = (min(float(y1), float(y2)), max(float(y1), float(y2)))
            if bx2 <= bx1 or by2 <= by1:
                return {
                    "success": False,
                    "error": "x1/x2 and y1/y2 must define a non-degenerate rectangle",
                }
        else:
            comp_rows = await _q(
                "eSchComponent",
                "Designator.Text,BoundingRectangle.X1,BoundingRectangle.Y1,"
                "BoundingRectangle.X2,BoundingRectangle.Y2,Location.X,Location.Y,"
                "VisibleLabels",
            )
            desig_rows = await _q(
                "eDesignator",
                "Text,BoundingRectangle.X1,BoundingRectangle.Y1,"
                "BoundingRectangle.X2,BoundingRectangle.Y2,IsHidden",
            )
            wire_rows = await _q(
                "eWire",
                "Vertex.1.X,Vertex.1.Y,Vertex.2.X,Vertex.2.Y",
            )
            port_rows = await _q(
                "ePowerObject",
                "Text,Location.X,Location.Y,BoundingRectangle.X1,"
                "BoundingRectangle.Y1,BoundingRectangle.X2,BoundingRectangle.Y2",
            )
            netlabel_rows = await _q(
                "eNetLabel",
                "Text,Location.X,Location.Y,BoundingRectangle.X1,"
                "BoundingRectangle.Y1,BoundingRectangle.X2,BoundingRectangle.Y2",
            )
            bounds, found_designators, not_found = compute_group_bounds(
                designators or [],
                comp_rows,
                desig_rows,
                wire_rows,
                port_rows,
                netlabel_rows,
                padding_mils=padding_mils,
                title_headroom_mils=title_headroom_mils,
                has_title=bool(title.strip()),
            )
            if bounds is None:
                return {
                    "success": False,
                    "error": "None of the requested designators were found on the sheet",
                    "not_found": not_found,
                }
            bx1, by1, bx2, by2 = bounds

        inferred = (
            infer_sheet_box_style(existing_boxes)
            if match_sheet
            else {
                "line_style": 1,
                "line_width": 1,
                "color": 0,
                "title_font_id": 1,
                "title_color": 0,
                "matched_sheet": False,
            }
        )
        final_style = LINE_STYLE_MAP[style_key] if style_key else inferred["line_style"]
        final_width = int(line_width) if line_width is not None else inferred["line_width"]
        final_color = int(color) if color is not None else inferred["color"]
        final_font = (
            int(title_font_id)
            if title_font_id is not None
            else inferred["title_font_id"]
        )
        final_title_color = (
            int(color) if color is not None else inferred["title_color"]
        )

        overlaps = find_box_overlaps((bx1, by1, bx2, by2), existing_boxes)
        ops = build_group_box_create_ops(
            bx1, by1, bx2, by2,
            line_style=final_style,
            line_width=final_width,
            color=final_color,
            title=title,
            title_font_id=final_font,
            title_color=final_title_color,
        )
        create_result = await obj_batch_create(ops)
        ok = bool(
            isinstance(create_result, dict)
            and create_result.get("failed", 0) == 0
            and create_result.get("created", 0) == len(ops)
        )
        notes: list[str] = []
        problems = (create_result.get("property_problems") or []
                    if isinstance(create_result, dict) else [])
        style_name: Optional[str] = LINE_STYLE_NAMES.get(final_style, str(final_style))
        if any("LineStyle" in str(p) for p in problems):
            notes.append(f"the box is placed, but not drawn {style_name}: a rectangle's "
                         "LineStyle is set from Altium 25 only")
            style_name = None
        if match_sheet and any(b.line_style is None for b in existing_boxes):
            notes.append("the line style of the boxes on the sheet could not be read, "
                         "so it was not matched")
        return {
            "success": ok,
            **({"note": "; ".join(notes)} if notes else {}),
            "bbox": {
                "x1": bx1,
                "y1": by1,
                "x2": bx2,
                "y2": by2,
                "width": round(bx2 - bx1, 2),
                "height": round(by2 - by1, 2),
            },
            "title": title.strip(),
            "style": {
                "line_style": style_name,
                "line_width": final_width,
                "color": final_color,
                "title_font_id": final_font,
                "matched_sheet": inferred["matched_sheet"],
            },
            "designators_found": found_designators,
            "not_found": not_found,
            "overlaps_existing_boxes": overlaps,
            "create_result": create_result,
        }

    @mcp.tool()
    async def sch_place_line(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        line_width: int = 1,
    ) -> dict[str, Any]:
        """Place a decorative line on the active schematic.

        This is a graphic line, not a signal wire. Use `sch_place_wires`
        for electrical connections. Use this for hand-drawn borders,
        arrows, diagram overlays.

        Args:
            x1, y1, x2, y2: Endpoints in mils
            line_width: 1 (small), 2 (medium), 3 (large)

        Returns:
            Dictionary confirming line placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_line",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "line_width": str(line_width),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_note(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        text: str,
    ) -> dict[str, Any]:
        """Place a text-box note on the active schematic.


        Args:
            x1, y1, x2, y2: Note box corners in mils
            text: Note content

        Returns:
            Dictionary confirming note placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_note",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "text": text,
            },
        )
        return result

    @mcp.tool()
    async def sch_place_sheet_symbol(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        sheet_file_name: str,
        sheet_name: str = "",
        repeat_first: int = 0,
        repeat_last: int = 0,
    ) -> dict[str, Any]:
        """Place a sheet symbol for a child .SchDoc of the project (exact
        file name). Add entries with sch_place_sheet_entry.

        Args:
            x1, y1, x2, y2: Corners in mils.
            sheet_file_name: e.g. "PSU.SchDoc".
            sheet_name: Default: the file name.
            repeat_first, repeat_last: Channels, e.g. 1 and 4, named
                Repeat(sheet_name,1,4).
        """
        if repeat_first or repeat_last:
            if not 0 <= repeat_first <= repeat_last or not sheet_name.strip():
                return {"ok": False, "reason": "repeat needs a sheet_name and "
                        "0 <= repeat_first <= repeat_last"}
            sheet_name = f"Repeat({sheet_name.strip()},{repeat_first},{repeat_last})"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_sheet_symbol",
            {
                "x1": str(x1),
                "y1": str(y1),
                "x2": str(x2),
                "y2": str(y2),
                "sheet_file_name": sheet_file_name,
                "sheet_name": sheet_name,
            },
        )
        return result

    @mcp.tool()
    async def sch_autoposition_labels(
        names: Optional[list[str]] = None,
        method: str = "rotate",
    ) -> dict[str, Any]:
        """Put part designators and comments, and sheet-symbol names and file
        names, back where Altium positions them, on the active schematic.

        For labels left at the sheet origin (the bottom-left corner) or
        anywhere odd after a scripted placement. Each label's auto-position
        is turned back on and Altium is made to position it, as rotating a
        part and rotating it back does by hand. A label moved on purpose
        (obj_modify Designator.Location.X) loses that position.

        Args:
            names: Designators and sheet names to fix; none means every
                part and sheet symbol on the sheet.
            method: What makes Altium reposition: "rotate" (90 degrees and
                back), "move" (one grid step and back) or "modify" (an
                edit with no change).

        Returns:
            ``count`` and per object ``name``, ``kind``, ``location`` and
            every label ``before`` and ``after`` (x, y in mils and
            autoposition).
        """
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        bad = [n for n in names if "|" in n]
        if bad:
            return {"ok": False, "reason": f"a name cannot contain '|': {bad}"}
        if method not in ("rotate", "move", "modify"):
            return {"ok": False, "reason": "method is rotate, move or modify"}
        return await get_bridge().send_command_async(
            "generic.autoposition_labels",
            {"names": "|".join(names), "method": method})

    @mcp.tool()
    async def sch_place_sheet_entry(
        sheet_name: str,
        entry_name: str,
        io_type: str = "unspecified",
        side: str = "left",
        distance_from_top: float = 100,
        font_id: int = 0,
        repeat: bool = False,
    ) -> dict[str, Any]:
        """Place an entry on a sheet symbol; it joins the child sheet's
        port of the same name.

        Args:
            sheet_name: The symbol's name (a repeated one by its plain name).
            entry_name: The child port's name.
            repeat: One signal per channel, named Repeat(entry_name).
            io_type: "input" | "output" | "bidirectional" | "unspecified"
            side: "left" | "right" | "top" | "bottom"
            distance_from_top: Along the side, in mils.
            font_id: 0 takes the sheet's entry font, else its net labels'.

        Returns:
            Where it was placed and ``font_id``.
        """
        if repeat and not entry_name.strip().lower().startswith("repeat("):
            entry_name = f"Repeat({entry_name.strip()})"
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_sheet_entry",
            {
                "sheet_name": sheet_name,
                "entry_name": entry_name,
                "io_type": io_type,
                "side": side,
                "distance_from_top": _mils(distance_from_top),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_bus_entry(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> dict[str, Any]:
        """Place a bus entry (45 degree stub) connecting a wire to a bus.

        Bus entries are the angled stubs that tap a single-signal wire
        off a bus line. Start point should sit on the bus; end point
        should sit on the wire (both usually at 45 degrees offset).

        Args:
            x1, y1: Start coordinates in mils (typically on the bus)
            x2, y2: End coordinates in mils (typically on the wire)

        Returns:
            Dictionary confirming bus entry placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_bus_entry",
            {"x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2)},
        )
        return result

    @mcp.tool()
    async def sch_set_sheet_size(
        style: str = "",
        custom_width: int = 0,
        custom_height: int = 0,
        orientation: str = "",
        reopen: bool = True,
    ) -> dict[str, Any]:
        """Set the sheet size / template style of the active schematic.

        Changes SheetStyle on the current SchDoc. Use a named style
        (A-E, A0-A4, Letter, Legal, Tabloid) or "Custom" with explicit
        width and height in mils. Give ``style``, ``orientation`` or both.

        Saves the sheet, closes it and opens it again: ERC keeps judging
        a sheet by its old frame until then. ``reopen=False`` changes the
        size and writes nothing. With the dashboard's Saving switch off
        the save is refused and the sheet stays open as it is;
        ``reopened`` says which happened.

        Args:
            style: Sheet size name, e.g. "A", "A3", "A4", "Letter", "Custom"
            custom_width: Custom sheet width in mils (only if style="Custom")
            custom_height: Custom sheet height in mils (only if style="Custom")
            orientation: "landscape" or "portrait"; empty leaves it as is
            reopen: False leaves the sheet unsaved and open.

        Returns:
            Dictionary confirming the style change, with ``reopened``.
        """
        orientation = orientation.strip().lower()
        if orientation not in ("", "landscape", "portrait"):
            return {"success": False, "error": (
                f"orientation must be landscape or portrait, not {orientation!r}")}
        if not style.strip() and not orientation:
            return {"success": False, "error": "give style, orientation or both"}
        params = {
            "style": style,
            "custom_width": str(custom_width),
            "custom_height": str(custom_height),
        }
        if orientation:
            params["orientation"] = orientation
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.set_sheet_size", params)
        if isinstance(result, dict) and result.get("success") is not False:
            result["reopened"] = (await _reopen_sheet(bridge) if reopen
                                  else dict(_NOT_REOPENED))
        return result

    @mcp.tool()
    async def sch_set_sheet_options(
        zones_x: Optional[int] = None,
        zones_y: Optional[int] = None,
        margin_width: Optional[float] = None,
        border_style: Optional[int] = None,
        reference_zones: Optional[bool] = None,
        show_template_graphics: Optional[bool] = None,
        custom_zones_x: Optional[int] = None,
        custom_zones_y: Optional[int] = None,
        custom_margin_width: Optional[float] = None,
        title_block_on: Optional[bool] = None,
        border_on: Optional[bool] = None,
        zone_origin: Optional[str] = None,
        document_font_id: Optional[int] = None,
        sheet_color: Optional[str] = None,
        border_color: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, or set, the active sheet's reference zones and where they
        are counted from, margin, border style, template graphics, title
        block, border, sheet and border colours and document font. Call
        with nothing to read. With a schematic library in front only
        sheet_color and border_color apply.

        On a standard sheet size the zones and margin follow the size, so
        zones_x, zones_y and margin_width do not take; the custom_* ones
        apply to a custom-size sheet. Every value is read back; one that
        did not take is in ``not_applied``. Nothing is saved.

        Args:
            zones_x, zones_y: Reference zones across and down (from 1).
            margin_width: Sheet margin in mils.
            border_style: Altium's border style number (read one back
                first; 0 is the standard border).
            reference_zones: Show the zone letters and numbers.
            show_template_graphics: Show the template's graphics.
            custom_zones_x, custom_zones_y, custom_margin_width: The same
                for a custom-size sheet.
            title_block_on, border_on: Show Altium's standard title block
                and the sheet border.
            zone_origin: Where the zones are counted from: "upper_left"
                (Altium's default) or "bottom_right" (zone 1 and zone A in
                the bottom right corner).
            document_font_id: The sheet's document font, a font id from
                obj_get_font_id in this session; one that names no font is
                refused.
            sheet_color, border_color: The sheet's background colour and
                the colour of its border and zone frame, "#RRGGBB".

        Returns:
            ``changed``, ``options`` (read back after any write; colours
            as "#RRGGBB" with Altium's BGR integer beside them as
            ``sheet_color_bgr`` and ``border_color_bgr``; the font as
            ``document_font_id`` and ``document_font``, its name, size and
            style) and ``not_applied``.
        """
        params: dict[str, Any] = {}
        for key, value in (("zones_x", zones_x), ("zones_y", zones_y),
                           ("custom_zones_x", custom_zones_x),
                           ("custom_zones_y", custom_zones_y),
                           ("border_style", border_style)):
            if value is not None:
                if value < (0 if key == "border_style" else 1):
                    return {"ok": False, "reason": f"{key} is out of range"}
                params[key] = str(int(value))
        for key, value in (("margin_width", margin_width),
                           ("custom_margin_width", custom_margin_width)):
            if value is not None:
                if value < 0:
                    return {"ok": False, "reason": f"{key} is mils from 0"}
                params[key] = str(value)
        for key, value in (("reference_zones", reference_zones),
                           ("show_template_graphics", show_template_graphics),
                           ("title_block_on", title_block_on),
                           ("border_on", border_on)):
            if value is not None:
                params[key] = "true" if value else "false"
        if zone_origin is not None and zone_origin.strip():
            zone = zone_origin.strip().lower().replace(" ", "_").replace("-", "_")
            if zone not in ("upper_left", "bottom_right"):
                return {"ok": False, "reason": (
                    f"zone_origin is upper_left or bottom_right, not {zone_origin!r}")}
            params["zone_origin"] = zone
        if document_font_id is not None:
            if not 1 <= document_font_id <= 99_999_999:
                return {"ok": False, "reason": (
                    "document_font_id is a font id from 1; obj_get_font_id gives one")}
            params["document_font_id"] = str(int(document_font_id))
        for key, value in (("sheet_color", sheet_color), ("border_color", border_color)):
            if value is not None and value.strip():
                bgr = _hex_to_bgr(value)
                if bgr is None:
                    return {"ok": False, "reason": f"{key} {value!r} is not #RRGGBB"}
                params[key] = str(bgr)
        reply = await get_bridge().send_command_async("generic.sheet_options", params)
        if not isinstance(reply, dict):
            return reply
        got = reply.get("options")
        if not isinstance(got, dict):
            got = {}
        if params:
            keys = {"margin_width": "margin_width_mils",
                    "custom_margin_width": "custom_margin_width_mils"}
            missed = []
            for key, sent in params.items():
                have = got.get(keys.get(key, key))
                if isinstance(have, bool):
                    ok = have == (sent == "true")
                elif key == "zone_origin":
                    ok = have == sent
                else:
                    try:
                        ok = abs(float(have) - float(sent)) < 0.01
                    except (TypeError, ValueError):
                        ok = False
                if not ok:
                    missed.append(key)
            reply["not_applied"] = missed
        for key in ("sheet_color", "border_color"):
            if key in got:
                got[key + "_bgr"] = got[key]
                got[key] = _bgr_to_hex(got[key])
        return reply

    @mcp.tool()
    async def sch_sheet_template(
        action: str = "get",
        template_file: str = "",
        vault: bool = False,
        file_path: str = "",
        vault_guid: str = "",
        revision_guid: str = "",
        parameter_action: str = "",
    ) -> dict[str, Any]:
        """Read, set, update or remove the sheet template (.SchDot) of a
        schematic sheet, with no dialog.

        A template carries the sheet size, the border and the company
        title block. Setting one switches the standard title block off
        and keeps the sheet's parameters (Title and the rest), which the
        title block then shows. Altium's own update and remove commands
        ask for a scope in a dialog; these do not, and act on one sheet.
        Every action is read back.

        A template on the Altium server is set by its vault and revision
        GUIDs instead of a file: Altium downloads it and the sheet keeps
        the link. Read the GUIDs off a sheet already linked (get with
        vault=True) or from the server; the workspace template lists are
        not reachable here. "update" keeps a link: with revision_guid it
        moves the sheet to that revision, without arguments it applies
        the revision the sheet is linked to again (it does not look for
        a newer one).

        Args:
            action: "get" (default), "set", "update" or "remove".
            template_file: A local .SchDot for "set". For "update" it is
                optional: without it a sheet linked to the server updates
                from the server, any other reads its own template file
                again (it must still exist on this machine). A local file
                replaces a server link.
            vault: Also read the vault link (vault, item and revision
                GUIDs and names); always read after a server set or update.
            file_path: The sheet (.SchDoc). Empty uses the sheet in front.
                Set and update bring a named sheet forward for Altium's
                template command and then restore the view you had.
            vault_guid, revision_guid: A server template for "set" or
                "update", in place of template_file; both together.
            parameter_action: What a server "set" does to the sheet's
                parameters: "add_new" (default, adds the template's
                parameters the sheet lacks), "none", "override_all" (the
                template's values replace the sheet's) or "auto".

        Returns:
            ``applied`` (the sheet reads back as asked: the file, or the
            vault and revision asked with a template file),
            ``template_source`` ("local" or "server", for set and
            update), ``asked`` (the GUIDs a server call used),
            ``template_file``, ``template_before``, ``template_objects``,
            ``template_graphics``, ``sheet_style``, ``title_block_on``,
            ``border_on``; ``removed`` for "remove"; ``vault``.
        """
        action = (action or "get").strip().lower()
        if action not in ("get", "set", "update", "remove"):
            return {"ok": False,
                    "reason": "action is get, set, update or remove"}
        params: dict[str, Any] = {"action": action}
        server = bool(vault_guid or revision_guid)
        if template_file:
            if action not in ("set", "update"):
                return {"ok": False,
                        "reason": "template_file is for set and update"}
            if server:
                return {"ok": False,
                        "reason": "give template_file or vault_guid and "
                                  "revision_guid, not both"}
            if not template_file.lower().endswith(".schdot"):
                return {"ok": False,
                        "reason": "template_file must be a .SchDot file"}
            params["template_file"] = template_file
        elif action == "set" and not server:
            return {"ok": False, "reason": "set needs template_file, or "
                                           "vault_guid and revision_guid"}
        if server:
            if action not in ("set", "update"):
                return {"ok": False, "reason": "vault_guid and revision_guid "
                                               "are for set and update"}
            vguid, rguid = template_guid(vault_guid), template_guid(revision_guid)
            if not vguid or not rguid:
                return {"ok": False,
                        "reason": "vault_guid and revision_guid are both "
                                  "needed, each as 8-4-4-4-12 hex digits; "
                                  "get with vault=True reads them off a "
                                  "linked sheet"}
            params["vault_guid"] = vguid
            params["revision_guid"] = rguid
        if parameter_action:
            word = str(parameter_action).strip().lower()
            if not (server and action == "set"):
                return {"ok": False, "reason": "parameter_action is for a "
                                               "set from the server"}
            if word not in TEMPLATE_PARAMETER_ACTIONS:
                return {"ok": False, "reason": "parameter_action is none, "
                                               "add_new, override_all or auto"}
            params["parameter_action"] = word
        if vault:
            params["vault"] = "true"
        if file_path:
            params["file_path"] = file_path
        reply = await get_bridge().send_command_async(
            "generic.sheet_template", params)
        if isinstance(reply, dict) and reply.get("applied") is False:
            reply["ok"] = False
            if reply.get("template_source") == "server":
                reply["reason"] = ("the sheet does not read back the vault "
                                   "and revision asked with a template "
                                   "file: see asked, vault and template_file")
            else:
                reply["reason"] = ("the sheet does not read back as asked: "
                                   "see template_file and template_objects")
        return reply

    @mcp.tool()
    async def sch_audit_outside_sheet(limit: int = 100,
                                      apply: bool = False) -> dict[str, Any]:
        """Find anything drawn outside the active schematic's sheet, and
        with ``apply`` bring it back inside.

        Reads the sheet's REAL frame from Altium (an A3 frame is 15500 x
        11100 mils, not A3 paper), every object's bounding box, and the
        template's own graphics, which become the title-block keep-out
        rather than objects. Reports what is past the border or over the
        title block, then a verdict:
        - ``fits``: nothing outside.
        - ``shift``: the drawing fits once moved by ``dx``, ``dy``.
        - ``enlarge``: it does not fit; ``to_size`` is the first larger
          sheet of the SAME family (A4 -> A3, ANSI A -> B) that holds it.
        - ``too_big``: nothing in the family holds it.
        A shift is whole 100 mil steps, so everything stays on the grid.

        ``apply`` (default False, which changes nothing) fixes it the
        preferred way first: a ``shift`` moves EVERY object on the sheet
        by dx, dy, wires and labels with the parts, so no connection
        changes. An ``enlarge`` on a sheet without a template sets the
        larger sheet size, then shifts if that is still needed. A sheet
        drawn from a template is not enlarged here: ``to_template`` names
        the same-family template to move it to. ``actions`` lists what was
        done and the reply is the audit after it. An enlarge SAVES the
        sheet and reopens it, as sch_set_sheet_size does, unless the
        dashboard's Saving switch is off.
        """
        from eda_agent.design.sheet_fit import Box, fit_report

        bridge = get_bridge()

        async def audit() -> dict[str, Any]:
            frame = await bridge.send_command_async(
                "generic.get_sheet_frame", {"limit": "20000"})
            if not isinstance(frame, dict) or "frame_x" not in frame:
                return {"ok": False, "reason": "could not read the sheet frame",
                        "reply": frame}
            return _outside_sheet_report(frame, Box, fit_report, limit)

        report = await audit()
        if not apply or not report.get("ok"):
            return report
        actions: list[dict[str, Any]] = []
        first = report.get("verdict")
        if first == "enlarge":
            if report.get("template"):
                report["actions"] = actions
                report["not_applied"] = (
                    "the sheet uses a template; move it to "
                    f"{report.get('to_template') or 'a larger template'} "
                    "first, then run this again to shift what remains")
                return report
            to = str(report.get("to_size", ""))
            if to.upper() not in _SHEET_STYLES_SETTABLE:
                report["actions"] = actions
                report["not_applied"] = f"sheet size {to} cannot be set by script"
                return report
            reply = await bridge.send_command_async(
                "generic.set_sheet_size", {"style": to, "custom_width": "0",
                                           "custom_height": "0"})
            actions.append({"action": "set_sheet_size", "to": to,
                            "reply": reply,
                            "reopened": await _reopen_sheet(bridge)})
            report = await audit()
        if report.get("ok") and report.get("verdict") == "shift":
            dx, dy = int(report["dx"]), int(report["dy"])
            reply = await bridge.send_command_async(
                "generic.shift_sheet", {"dx": str(dx), "dy": str(dy)})
            actions.append({"action": "shift", "dx": dx, "dy": dy,
                            "reply": reply})
            report = await audit()
        report["actions"] = actions
        report["verdict_before"] = first
        return report

    @mcp.tool()
    async def sch_place_bus(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
    ) -> dict[str, Any]:
        """Place a bus segment between two XY coordinates on the active schematic.

        Name it with a net label in bus syntax (DATA[0..7]), then add bus
        entries and wires.

        Args:
            x1: Start X coordinate in mils
            y1: Start Y coordinate in mils
            x2: End X coordinate in mils
            y2: End Y coordinate in mils

        Returns:
            Dictionary confirming bus placement with coordinates
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_bus",
            {"x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2)},
        )
        return result

    @mcp.tool()
    async def sch_place_net_label(
        text: str,
        x: float,
        y: float,
        orientation: int = 0,
    ) -> dict[str, Any]:
        """Place a net label at coordinates on the active schematic.

        The label takes the font most of the sheet's net labels use, and
        Altium's native net-label maroon (Color 128) always.

        Args:
            text: Net name for the label (e.g., "VCC", "GND", "SDA")
            x: X coordinate in mils
            y: Y coordinate in mils
            orientation: Label rotation (0=0deg, 1=90deg, 2=180deg, 3=270deg)

        Returns:
            Dictionary confirming placement
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_net_label",
            {
                "text": text,
                "x": str(x),
                "y": str(y),
                "orientation": str(orientation),
            },
        )
        return result

    @mcp.tool()
    async def sch_place_port(
        name: str,
        x: float,
        y: float,
        style: str = "right",
        io_type: str = "bidirectional",
        width: float = 0,
        font_id: int = 0,
    ) -> dict[str, Any]:
        """Place a port on the active schematic for inter-sheet connectivity.

        Args:
            name: Port name (maps to net name)
            x: X coordinate in mils
            y: Y coordinate in mils
            style: The port's axis: "horizontal" (also "none", "left",
                "right", "left_right") or "vertical" (also "top",
                "bottom"). Altium keeps only the axis; the arrows follow
                io_type and the end that is wired.
            io_type: I/O direction, "unspecified", "output", "input", "bidirectional"
            width: Port length in mils. Auto-size is turned off so it
                holds; 0 leaves the port sizing itself to its name.
            font_id: The port's font. 0 takes the font the sheet's ports
                already use, else its net labels' font.

        Returns:
            ``font_id``, ``width`` and ``auto_size`` read back.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_port",
            {
                "name": name,
                "x": _mils(x),
                "y": _mils(y),
                "style": style,
                "io_type": io_type,
                "width": _mils(width),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_tidy_port_references(
        sheet_path: str,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Move each port's cross-reference off its wire, to the free end.

        A port moved without its wire keeps its "Sheet[zone]" reference on
        the wired end, over the wire. Each reference goes 20 mil past the
        free end. Vertical ports are ``skipped``. The sheet is not saved.

        Args:
            sheet_path: The .SchDoc.
            dry_run: True (default) only lists what would move.

        Returns:
            ``to_move`` (port, which end is wired and how that was decided,
            x and justification now and new), ``already_right``,
            ``skipped`` (with why), ``orphan_references``; once written
            ``moved`` and ``not_moved``.
        """
        from ..design.port_reference_side import place_references

        bridge = get_bridge()
        scope = scope_to_wire(f"doc:{sheet_path}")

        async def query(kind: str, fields: str, where: str = "") -> list:
            reply = await bridge.send_command_async("generic.query_objects", {
                "scope": scope, "object_type": kind, "filter": where,
                "properties": fields})
            return (reply.get("objects") or []) if isinstance(reply, dict) else []

        ports = await query("ePort", "Name,Location.X,Location.Y,Width,Style,ConnectedEnd")
        references = await query(
            "eParameter", "Name,Text,Location.X,Location.Y,Justification", "Name=CrossRef")
        result = place_references(
            ports, await query("eWire", "Vertices"), references,
            await query("ePin", "ConnectionX,ConnectionY"))
        result.update(sheet_path=sheet_path, dry_run=dry_run,
                      ports=len(ports), references=len(references))
        if not references:
            result["note"] = ("The sheet has no CrossRef parameters: Port Cross "
                              "References is off, or the project was not compiled "
                              "after turning it on.")
        if dry_run:
            return result
        moved, not_moved = [], []
        for entry in result["to_move"]:
            reply = await bridge.send_command_async("generic.modify_objects", {
                "scope": scope, "object_type": "eParameter",
                "filter": "|".join(["Name=CrossRef", f"Location.X={_mils(entry['x'])}",
                                    f"Location.Y={_mils(entry['y'])}"]),
                "set": "|".join([f"Location.X={_mils(entry['new_x'])}",
                                 f"Justification={entry['new_justification']}"])})
            matched = reply.get("matched", 0) if isinstance(reply, dict) else 0
            (moved if matched == 1 else not_moved).append(
                {"port": entry["port"], "reply": reply})
        result.update(moved=moved, not_moved=not_moved)
        return result

    @mcp.tool()
    async def sch_place_power_port(
        text: str,
        x: float,
        y: float,
        style: str = "circle",
        orientation: int = -1,
        font_id: int = 0,
    ) -> dict[str, Any]:
        """Place a power port symbol (VCC, GND, etc.) on the active schematic.

        Args:
            text: Net name for the power port (e.g., "VCC", "GND", "+3V3")
            x: X coordinate in mils
            y: Y coordinate in mils
            style: Symbol style:
                "circle", circle symbol (default, typical for VCC)
                "arrow", arrow symbol
                "bar", bar/line symbol
                "wave", wave symbol
                "gnd_power", power ground symbol
                "gnd_signal", signal ground symbol
                "gnd_earth", earth ground symbol
                Any other name is refused rather than drawn as a circle.
            orientation: which way the glyph points from the connection
                point: 0=right, 1=up, 2=left, 3=down. Leave at -1 to let
                the bridge decide by style: the three ground glyphs point
                down, the supply glyphs (circle, arrow, bar, wave) point up.
            font_id: The net name's font. 0 takes the font the sheet's
                power ports already use, else its net labels' font.

        Returns:
            The placement, with the ``font_id`` the power port got.
        """
        style = (style or "circle").strip().lower()
        if style not in POWER_PORT_STYLES:
            return {
                "success": False,
                "error": f"Unknown power port style {style!r}. Use one of: "
                         + ", ".join(POWER_PORT_STYLES),
            }
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_power_port",
            {
                "text": text,
                "x": _mils(x),
                "y": _mils(y),
                "style": style,
                "orientation": str(int(orientation)),
                "font_id": str(int(font_id)),
            },
        )
        return result

    @mcp.tool()
    async def sch_get_sheet_parameters(
        file_path: str = "",
    ) -> dict[str, Any]:
        """Get title block parameters (title, revision, date, etc.) from a schematic sheet.

        Reads all parameters from the sheet without modifying anything.
        sch_sheet_parameters lists the same and adds, sets and removes
        them, sheet rules included.

        Args:
            file_path: Full path to a specific .SchDoc file. If empty, reads
                       from the active document.

        Returns:
            Dictionary with "count" and "parameters" array, each having
            "name" and "value" (and, as sch_sheet_parameters lists them,
            "index", "hidden", "system", "rule" ...)
        """
        bridge = get_bridge()
        params = {}
        if file_path:
            params["file_path"] = file_path
        result = await bridge.send_command_async(
            "generic.get_sheet_parameters", params
        )
        _add_rule_fields(result)
        return result

    @mcp.tool()
    async def sch_sheet_parameters(
        action: str = "list",
        file_path: str = "",
        name: str = "",
        index: Optional[int] = None,
        # str, not Optional[str]: the None default tells a missing value
        # from an empty one without offering "string or null".
        value: str = None,  # type: ignore[assignment]
        rule: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """List, add, set or remove a schematic sheet's own parameters (the
        title block fields and the sheet's design rules), never a part's.

        Args:
            action: "list", "add", "set" or "remove".
            file_path: The .SchDoc; empty = the sheet in front.
            name: The parameter. list: only those of that name.
            index: Its index as listed (set, remove). With name too, the
                two must agree; a name that repeats needs the index.
            value: The value to write (add, set). add makes a second
                parameter of a name already used (a note says so).
            rule: Instead of value, a sheet rule as its fields, e.g.
                {"RULEKIND": "Clearance", "NAME": "HV", "GAP": "20mil",
                "NETSCOPE": "DifferentNets", ...}; it is a parameter
                named Rule. The first rule goes into the sheet's empty
                system Rule (value *), later ones are new parameters.

        list gives each parameter's index, name, value, hidden,
        read_only_state (0 none, 1 name, 2 value, 3 both), system, rule,
        removable, and a rule's rule_fields. add writes it hidden: a
        sheet's own parameter is never drawn, and Altium reads every one
        back hidden after a reload. A system parameter (Title,
        Author, Rule ...) takes a value but is not removed: Altium makes it
        again, with the value *, on the next load. A value Altium holds
        read-only is refused. Each write is read back: applied is false
        when Altium did not keep it (a rule it did not take reads back as
        PcbType=ProtelPcb), and marks the sheet without saving it.

        Returns:
            list: count, parameters. add / set / remove: action, applied,
            parameter (read back; remove: as it was), saved false,
            pending_save true.
        """
        def refuse(message: str) -> dict[str, Any]:
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": f"{message}. Nothing was changed."}}

        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "add", "set", "remove"):
            return refuse("action is list, add, set or remove")
        pname = name.strip() if isinstance(name, str) else ""
        if index is not None and (isinstance(index, bool)
                                  or not isinstance(index, int) or index < 0):
            return refuse("index is a whole number from 0, as listed")
        if value is not None and not isinstance(value, str):
            return refuse("value is text")
        if rule is not None:
            if value is not None:
                return refuse("give value or rule, not both")
            if pname and pname.lower() != "rule":
                return refuse("a sheet rule is a parameter named Rule; "
                              f"name it Rule, not {pname!r}")
            value, error = rule_text(rule, "rule")
            if error:
                return refuse(error)
            pname = pname or "Rule"
        elif value is not None and FILE_FIELD_SEPARATOR in value \
                and rule_fields(value):
            # A rule record copied out of a saved file: in memory Altium
            # joins the fields with '|'.
            value = value.replace(FILE_FIELD_SEPARATOR, RULE_FIELD_SEPARATOR)

        if act == "list":
            if value is not None or index is not None:
                return refuse("list takes file_path and name only")
            query = {"file_path": file_path} if file_path else {}
            reply = await get_bridge().send_command_async(
                "generic.get_sheet_parameters", query)
            _add_rule_fields(reply)
            if pname and isinstance(reply, dict) \
                    and isinstance(reply.get("parameters"), list):
                rows = [p for p in reply["parameters"] if isinstance(p, dict)
                        and str(p.get("name", "")).lower() == pname.lower()]
                reply["sheet_count"] = reply.get("count")
                reply["parameters"], reply["count"] = rows, len(rows)
            return reply

        if act == "add":
            if not pname:
                return refuse("add needs a name (or a rule)")
            if index is not None:
                return refuse("add takes no index: a new parameter goes "
                              "after the others")
            if value is None:
                return refuse("add needs a value (or a rule)")
            if pname.lower() == "rule" and not rule_fields(value):
                return refuse("a parameter named Rule holds a rule record; "
                              "give rule={\"RULEKIND\": ..., ...}")
        elif not pname and index is None:
            return refuse(f"{act} needs the parameter's index or name")
        elif act == "set" and value is None:
            return refuse("set needs a value or a rule")
        elif act == "remove" and value is not None:
            return refuse("remove takes the index or name only")

        ask: dict[str, str] = {"action": act}
        if file_path:
            ask["file_path"] = file_path
        if pname:
            ask["name"] = pname
        if index is not None:
            ask["index"] = str(index)
        if value is not None:
            ask["value"] = value
            ask["set_value"] = "true"
        if act == "add":
            # Altium hides a sheet's own parameters on load (seen on AD 25.8):
            # write it hidden now so the sheet reads the same before a reload.
            ask["hidden"] = "true"
        reply = await get_bridge().send_command_async(
            "generic.sheet_parameters", ask)
        if isinstance(reply, dict):
            _rule_row(reply.get("parameter"))
        return reply

    @mcp.tool()
    async def obj_copy(
        object_type: str,
        filter: str = "",
    ) -> dict[str, Any]:
        """Copy matching schematic objects to the clipboard.

        Selects objects matching the filter, copies them to the system
        clipboard, then clears selection.

        Args:
            object_type: Altium schematic object type (see `obj_query`)
            filter: Pipe-separated property=value conditions (AND logic)

        Returns:
            ``copied`` and ``selected`` (the objects that matched and were
            selected) and ``process`` (the Altium command run on them, empty
            when nothing matched). Altium does not report what the command
            put on the clipboard.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.copy_objects",
            {"object_type": object_type, "filter": filter},
        )
        return result

    @mcp.tool()
    async def obj_count(
        object_type: str,
        scope: str = "active_doc",
        filter: str = "",
        require_all_sheets: bool = False,
    ) -> dict[str, Any]:
        """Count objects of a type without reading their properties.

        On a board with NO filter Altium's own counter answers at once;
        with a filter it searches like `obj_query` (an indexed filter keeps
        that quick, see there).

        Args:
            object_type: Altium object type constant (see `obj_query` for options)
            scope: "active_doc" (default), "project", or
                "doc:C:\\path\\Sheet.SchDoc" for a specific loaded sheet.
                A PCB type counts the active board and takes no other
                scope (SCOPE_NOT_SUPPORTED).
            filter: Pipe-separated property=value conditions (AND logic)
            require_all_sheets: For project scope, withhold the count unless
                every schematic sheet was read. Never opens sheets. Run
                proj_load_sheets first if needed.

        Returns:
            Dictionary with "count" (and "sheets_processed" for project scope)
        """
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, count=0)
        try:
            wire_scope = scope_to_wire(scope)
        except ScopeError as exc:
            return scope_refusal(exc, count=0)
        if require_all_sheets and (problem := _strict_read_scope(wire_scope)):
            return problem
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": object_type, "scope": wire_scope, "filter": filter},
        )
        if require_all_sheets:
            problem = await _check_sheet_coverage(bridge, wire_scope, result)
            if problem:
                return problem
        # The PCB active-doc path runs the query handler, which ships a list of
        # (empty, since no properties were requested) objects alongside the
        # count. This tool only promises the count -- drop the wasteful array.
        if isinstance(result, dict):
            result.pop("objects", None)
        return result

    @mcp.tool()
    async def sch_place_no_erc(
        x: float,
        y: float,
        symbol: int | None = None,
        orientation: int | None = None,
        suppress_all: bool | None = None,
        active: bool | None = None,
        error_kinds: str = "",
        connection_pairs: str = "",
    ) -> dict[str, Any]:
        """Place a No ERC marker on a pin's connection end. By default it
        is active and suppresses every violation, as Altium's own does.

        Args:
            x, y: Location in mils.
            symbol: Altium's Symbol integer.
            orientation: Quarter turns, 0 to 3.
            suppress_all: False suppresses only ``error_kinds`` and
                ``connection_pairs`` (Altium's strings).
            active: False places it switched off.

        Returns:
            Every option read back. ``error_kinds`` and
            ``connection_pairs`` are left out while ``suppress_all`` reads
            back true: they suppress nothing more then, and they are some
            3 KB a marker.
        """
        if orientation is not None and orientation not in (0, 1, 2, 3):
            return {"ok": False, "reason": "orientation is 0, 1, 2 or 3"}
        args = {"x": str(x), "y": str(y), "error_kinds": error_kinds,
                "connection_pairs": connection_pairs}
        for key, value in (("symbol", symbol), ("orientation", orientation)):
            if value is not None:
                args[key] = str(int(value))
        for key, flag in (("suppress_all", suppress_all), ("active", active)):
            if flag is not None:
                args[key] = "true" if flag else "false"
        reply = await get_bridge().send_command_async("generic.place_no_erc", args)
        if isinstance(reply, dict) and reply.get("suppress_all") is True:
            reply = {k: v for k, v in reply.items()
                     if k not in ("error_kinds", "connection_pairs")}
        return reply

    @mcp.tool()
    async def sch_place_junction(
        x: float,
        y: float,
    ) -> dict[str, Any]:
        """Place a MANUAL junction at coordinates on the active schematic.

        A T NEEDS NONE: Altium draws a junction itself where a wire ends
        on another. Use this only where two wires CROSS and must connect;
        a plain crossing is not a connection.

        Args:
            x: X coordinate in mils
            y: Y coordinate in mils

        Returns:
            Dictionary confirming placement with coordinates
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_junction",
            {"x": str(x), "y": str(y)},
        )
        return result

    @mcp.tool()
    async def obj_get_document_info() -> dict[str, Any]:
        """Get comprehensive info about the active document.

        For schematics: file path, kind, sheet size, title block visibility,
        snap grid, visible grid, unit system, and custom dimensions.
        For PCB: file path, kind, origin, snap grid.

        Returns:
            Dictionary with document properties
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.get_document_info", {})
        return result

    @mcp.tool()
    async def obj_set_grid(
        snap_grid: float = 0,
        visible_grid: float = 0,
        snap_grid_on: Optional[bool] = None,
        visible_grid_on: Optional[bool] = None,
        hotspot_grid: float = 0,
        hotspot_grid_on: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Set the snap, visible and electrical grids for the active
        schematic. pcb_set_grids sets a board's grids.

        Args:
            snap_grid: Snap grid size in mils (0 = don't change); a metric
                grid in mils keeps its fraction (0.5 mm = 19.685)
            visible_grid: Visible grid size in mils (0 = don't change)
            snap_grid_on: Switch the snap grid on or off (None = don't change)
            visible_grid_on: Switch the visible grid on or off (None = don't change)
            hotspot_grid: Electrical grid in mils, how far a wire end is
                pulled onto a pin or wire (0 = don't change)
            hotspot_grid_on: Switch the electrical grid on or off (None =
                don't change)

        Returns:
            Dictionary with the resulting grid sizes and on/off state
        """
        bridge = get_bridge()
        params: dict[str, str] = {}
        if snap_grid > 0:
            params["snap_grid"] = format_length(snap_grid)
        if visible_grid > 0:
            params["visible_grid"] = format_length(visible_grid)
        if snap_grid_on is not None:
            params["snap_grid_on"] = "true" if snap_grid_on else "false"
        if visible_grid_on is not None:
            params["visible_grid_on"] = "true" if visible_grid_on else "false"
        if hotspot_grid > 0:
            params["hotspot_grid"] = format_length(hotspot_grid)
        if hotspot_grid_on is not None:
            params["hotspot_grid_on"] = "true" if hotspot_grid_on else "false"
        result = await bridge.send_command_async("generic.set_grid", params)
        return result

    @mcp.tool()
    async def sch_optimize_wires() -> dict[str, Any]:
        """Tidy the wires on the active sheet with Altium's own wire
        optimiser: wires that continue one another are joined and
        overlapping pieces trimmed. Connectivity is unchanged.

        Returns:
            ``sheet``, ``wires_before`` / ``wires_after`` and
            ``vertices_before`` / ``vertices_after``.
        """
        return await get_bridge().send_command_async("generic.optimize_wires", {})

    @mcp.tool()
    async def sch_reference_zones(
        kinds: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Where each part, net label, port, power port, sheet symbol and
        off-sheet connector sits on the active sheet, as the border zone
        a printed drawing is read by ("B3"). The zone is Altium's own; a
        sheet without zones gives an empty one.

        Args:
            kinds: Any of "component", "net_label", "port", "power_port",
                "sheet_symbol", "cross_sheet"; None for all.

        Returns:
            ``sheet``, ``count`` and ``objects``: each ``kind``, ``text``
            (designator, label, port or sheet name), ``zone`` and ``x`` /
            ``y`` in mils.
        """
        allowed = ("component", "net_label", "port", "power_port", "sheet_symbol",
                   "cross_sheet")
        params: dict[str, Any] = {}
        if kinds:
            wanted = [k.strip().lower() for k in kinds]
            bad = [k for k in wanted if k not in allowed]
            if bad:
                return {"ok": False, "reason": f"unknown kind {bad[0]}; kinds are "
                        + ", ".join(allowed)}
            params["kinds"] = ",".join(wanted)
        return await get_bridge().send_command_async("generic.reference_zones", params)

    @mcp.tool()
    async def sch_editor_options(
        snap_to_electrical_grid: Optional[bool] = None,
        electrical_grid_distance: Optional[int] = None,
        drag_orthogonal: Optional[bool] = None,
        components_cut_wires: Optional[bool] = None,
        optimize_wires: Optional[bool] = None,
        single_slash_negation: Optional[bool] = None,
        convert_special_strings: Optional[bool] = None,
        mark_manual_parameters: Optional[bool] = None,
        show_pin_direction: Optional[bool] = None,
        auto_zoom: Optional[bool] = None,
        click_clears_selection: Optional[bool] = None,
        double_click_runs_inspector: Optional[bool] = None,
        undo_levels: Optional[int] = None,
        pin_name_margin: Optional[int] = None,
        pin_number_margin: Optional[int] = None,
        multi_part_naming: Optional[int] = None,
        increment_primary: Optional[str] = None,
        increment_secondary: Optional[str] = None,
        power_ground_name: Optional[str] = None,
        signal_ground_name: Optional[str] = None,
        earth_name: Optional[str] = None,
        expand_designators: Optional[bool] = None,
        expand_net_labels: Optional[bool] = None,
        expand_ports: Optional[bool] = None,
        expand_sheet_number: Optional[bool] = None,
        expand_document_number: Optional[bool] = None,
        watermark_read_only_sheets: Optional[bool] = None,
        always_drag: Optional[bool] = None,
        use_printer_fonts: Optional[bool] = None,
        default_template: Optional[str] = None,
        increment_drops_leading_zero: Optional[bool] = None,
        ctrl_double_click_goes_down: Optional[bool] = None,
        confirm_selection_memory_clear: Optional[bool] = None,
        allow_device_sheet_editing: Optional[bool] = None,
        watermark_device_sheets: Optional[bool] = None,
        cutter_grid_multiple: Optional[int] = None,
        cutter_fixed_length: Optional[int] = None,
        physical_view_dim_level: Optional[int] = None,
        dot_grid: Optional[bool] = None,
        grid_color: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, or set, the schematic editor's preferences.

        These are Altium's own preferences and apply to every sheet. Call
        with nothing to read; every option set is read back.

        Args:
            snap_to_electrical_grid: Pull wire ends onto pins and wires.
            electrical_grid_distance: How far they are pulled (Altium's number).
            drag_orthogonal: Wires stay at right angles when dragging.
            components_cut_wires: A part dropped on a wire cuts it.
            optimize_wires: Join and trim overlapping wires.
            single_slash_negation: One leading backslash bars the whole name.
            convert_special_strings: Show special strings as values.
            mark_manual_parameters: Mark parameters moved by hand.
            show_pin_direction: Draw each pin's direction arrow.
            auto_zoom: Zoom to a part found by a cross-probe.
            click_clears_selection: A click on empty space clears it.
            double_click_runs_inspector: Double-click opens the Inspector.
            undo_levels: How many steps undo keeps.
            pin_name_margin: Gap from the body edge to a pin name, in mils.
            pin_number_margin: Gap from the body edge to a pin number, in mils.
            multi_part_naming: How multi-part designators are written
                (Altium's number: U1A, U1:1 ...).
            increment_primary: The step for repeated placement, e.g. "1".
            increment_secondary: The second step, e.g. "1".
            power_ground_name: Net name of a new power ground port.
            signal_ground_name: Net name of a new signal ground port.
            earth_name: Net name of a new earth port.
            expand_designators / expand_net_labels / expand_ports /
                expand_sheet_number / expand_document_number: In a multi-channel
                design, show these as they are on each channel, not as drawn.
            watermark_read_only_sheets: Mark sheets that cannot be edited.
            always_drag: Moving a part drags its wires along.
            use_printer_fonts: Draw text with the printer's fonts.
            default_template: The template file new sheets start from.
            increment_drops_leading_zero: Repeated placement drops a
                leading zero (R09 is followed by R10, not R010).
            ctrl_double_click_goes_down: Ctrl + double-click opens a sheet symbol's sheet.
            confirm_selection_memory_clear: Ask before a selection memory is cleared.
            allow_device_sheet_editing: Device sheets may be edited.
            watermark_device_sheets: Mark device sheets.
            cutter_grid_multiple: The wire cutter's length in snap grids.
            cutter_fixed_length: The wire cutter's fixed length, in mils.
            physical_view_dim_level: How far the physical view dims what
                is not in focus (Altium's number).
            dot_grid: Draw the visible grid as dots, not lines.
            grid_color: The grid's colour, "#RRGGBB".

        Returns:
            ``options`` (by name, with ``grid_color_bgr``), ``changed``,
            ``redrawn``, ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {
            "snap_to_electrical_grid": snap_to_electrical_grid,
            "electrical_grid_distance": electrical_grid_distance,
            "drag_orthogonal": drag_orthogonal,
            "components_cut_wires": components_cut_wires,
            "optimize_wires": optimize_wires,
            "single_slash_negation": single_slash_negation,
            "convert_special_strings": convert_special_strings,
            "mark_manual_parameters": mark_manual_parameters,
            "show_pin_direction": show_pin_direction,
            "auto_zoom": auto_zoom,
            "click_clears_selection": click_clears_selection,
            "double_click_runs_inspector": double_click_runs_inspector,
            "undo_levels": undo_levels,
            "pin_name_margin": pin_name_margin,
            "pin_number_margin": pin_number_margin,
            "multi_part_naming": multi_part_naming,
            "increment_primary": increment_primary,
            "increment_secondary": increment_secondary,
            "power_ground_name": power_ground_name,
            "signal_ground_name": signal_ground_name,
            "earth_name": earth_name,
            "expand_designators": expand_designators,
            "expand_net_labels": expand_net_labels,
            "expand_ports": expand_ports,
            "expand_sheet_number": expand_sheet_number,
            "expand_document_number": expand_document_number,
            "watermark_read_only_sheets": watermark_read_only_sheets,
            "always_drag": always_drag,
            "use_printer_fonts": use_printer_fonts,
            "default_template": default_template,
            "increment_drops_leading_zero": increment_drops_leading_zero,
            "ctrl_double_click_goes_down": ctrl_double_click_goes_down,
            "confirm_selection_memory_clear": confirm_selection_memory_clear,
            "allow_device_sheet_editing": allow_device_sheet_editing,
            "watermark_device_sheets": watermark_device_sheets,
            "cutter_grid_multiple": cutter_grid_multiple,
            "cutter_fixed_length": cutter_fixed_length,
            "physical_view_dim_level": physical_view_dim_level,
            "dot_grid": dot_grid,
            "grid_color": None,
        }
        if grid_color is not None and grid_color.strip():
            values["grid_color"] = _hex_to_bgr(grid_color)
            if values["grid_color"] is None:
                return {"ok": False, "reason": f"grid_color {grid_color!r} is not #RRGGBB"}
        for key, value in values.items():
            if isinstance(value, int) and not isinstance(value, bool) and value < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        # Altium keeps the pin margins at 10000 to the mil, like every
        # schematic length (measured: its defaults read 500000 and 800000,
        # 50 and 80 mils).
        for key in _SCH_MARGINS:
            if values[key] is not None:
                values[key] = values[key] * 10000
        reply = await run_options("generic.sch_editor_options", _SCH_EDITOR_OPTIONS, values)
        options = reply.get("options") if isinstance(reply, dict) else None
        if isinstance(options, dict):
            for key in _SCH_MARGINS:
                if isinstance(options.get(key), int):
                    options[key] = options[key] / 10000
            if "grid_color" in options:
                options["grid_color_bgr"] = options["grid_color"]
                options["grid_color"] = _bgr_to_hex(options["grid_color"])
        return reply

    @mcp.tool()
    async def sch_set_units(
        unit: str,
    ) -> dict[str, Any]:
        """Set the unit system for the active schematic.

        `obj_get_document_info` reads the current one.

        Args:
            unit: one of
                "mil"           , imperial, mils (0.001 in)
                "inch"          , imperial, inches
                "dxp"           , DXP default
                "auto_imperial" , auto-scaled imperial display
                "mm"            , metric, millimetres
                "cm"            , metric, centimetres
                "m"             , metric, metres
                "auto_metric"   , auto-scaled metric display

        Returns:
            Dictionary confirming the change, with the resulting
            unit_system ("imperial" or "metric").
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.set_sch_units", {"unit": unit}
        )
        return result

    @mcp.tool()
    async def sch_add_directive(
        x: float,
        y: float,
        param_name: str = "",
        param_value: str = "",
        parameters: dict[str, str] | None = None,
        style: int | None = None,
        orientation: int | None = None,
        parameter_list: list[dict[str, Any]] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Place a directive ON a wire of the active schematic; its
        parameters (e.g. NetClass=PWR) go to that net. For an area, use
        sch_place_blanket.

        Args:
            x, y: Location in mils.
            param_name, param_value: One parameter.
            parameters: Several, e.g. {"NetClass": "PWR", "Width": "20"}.
            style: Altium's Style integer.
            orientation: Quarter turns, 0 to 3.
            parameter_list: Instead of parameters: [{"name", "value",
                "hidden"}, ...] in order; names may repeat, values may
                hold '=' and '|'. {"rule": {"RULEKIND": "Length", ...}}
                instead of a value makes a Rule parameter.
            name: The directive's own name (default: its first parameter's).

        Returns:
            The ``directive`` read back, each parameter with ``hidden``.
        """
        fields, error = directive_parameter_fields(parameter_list, name)
        if error:
            return {"ok": False, "reason": error}
        params = dict(parameters or {})
        if parameter_list is not None and (params or param_name):
            return {"ok": False, "reason": "give parameter_list or "
                    "param_name / parameters, not both"}
        if not params and param_name:
            params = {param_name: param_value}
        if parameter_list is None and (
                not params or any(not k or any(c in f"{k}{v}" for c in "|=")
                                  for k, v in params.items())):
            return {"ok": False, "reason": "give param_name, parameters or "
                    "parameter_list; in param_name / parameters a name is "
                    "non-empty and neither may contain '|' or '=' (use "
                    "parameter_list for those, and for a Rule)"}
        if orientation is not None and orientation not in (0, 1, 2, 3):
            return {"ok": False, "reason": "orientation is 0, 1, 2 or 3"}
        args = {"x": str(x), "y": str(y), "param_name": param_name,
                "param_value": param_value,
                "parameters": "|".join(f"{k}={v}" for k, v in params.items()),
                **fields}
        if style is not None:
            args["style"] = str(int(style))
        if orientation is not None:
            args["orientation"] = str(orientation)
        return await get_bridge().send_command_async("generic.place_directive", args)

    @mcp.tool()
    async def sch_get_directives() -> dict[str, Any]:
        """Enumerate parameter-set directives on the active schematic sheet.

        Each with its location and the parameters it carries, including
        the directives held inside blankets (sch_get_blankets lists the
        blankets themselves and the nets they cover).

        Returns:
            Dictionary with ``directives`` array, each entry has
            ``name``, ``x``, ``y``, ``owner`` ("sheet", or "blanket" for
            one held inside a blanket) and a ``parameters`` list of
            ``{name, value, hidden}`` objects, plus ``count`` and
            ``in_blankets``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("generic.get_directives", {})
        return result

    @mcp.tool()
    async def sch_place_blanket(
        vertices: list[list[float]],
        parameters: dict[str, str] | None = None,
        directive_x: float | None = None,
        directive_y: float | None = None,
        line_style: int | None = None,
        collapsed: bool | None = None,
        color: int | None = None,
        area_color: int | None = None,
        parameter_list: list[dict[str, Any]] | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Place a blanket on the active schematic: a polygon whose directive
        applies to every net it encloses (a net class, a differential pair,
        No ERC over an area).

        Args:
            vertices: Outline as [[x, y], ...] in mils, at least 3 points.
            parameters: The directive's parameters, e.g. {"NetClass": "PWR"}.
                Omit for a bare blanket.
            parameter_list: Instead of parameters: [{"name", "value",
                "hidden"}, ...] in order; names may repeat, values may
                hold '=' and '|'. {"rule": {"RULEKIND": "Length", ...}}
                instead of a value makes a Rule parameter.
            name: The directive's own name (default: its first parameter's).
            directive_x, directive_y: Where the directive sits, in mils.
                Default: the first vertex, on the outline, which is where
                Altium reads a blanket's directive from.
            line_style: Outline style, as Altium's integer.
            collapsed: Draw the blanket collapsed.
            color, area_color: Border and fill, Altium's BGR integers;
                omitted, the user's blanket defaults. The fill is always
                see-through: the blanket is drawn above what it encloses
                (sch_set_draw_order sends it back), and Altium keeps no
                opaque blanket fill on save.

        Reshape: obj_modify eBlanket "Vertices=x1,y1,x2,y2,...".
        Coverage: sch_get_blankets after a compile.

        Returns:
            ``vertices``, ``color``, ``area_color``, ``transparent``,
            ``line_style`` and the ``directive`` read back.
        """
        if not vertices or len(vertices) < 3 or any(len(v) != 2 for v in vertices):
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": "vertices must be at least 3 [x, y] points in mils. "
                           "Nothing was placed."}}
        fields, error = directive_parameter_fields(parameter_list, name)
        if not error and parameter_list is not None and parameters:
            error = "give parameter_list or parameters, not both"
        if not error and name is not None and not parameters and parameter_list is None:
            error = "name needs parameters or parameter_list"
        if error:
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": f"{error}. Nothing was placed."}}
        for pname, value in (parameters or {}).items():
            if not pname or any(c in f"{pname}{value}" for c in "|="):
                return {"success": False, "error": {
                    "code": "INVALID_PARAMS",
                    "message": f"parameter {pname!r}={value!r}: a name must be "
                               "non-empty, and neither may contain '|' or '=' "
                               "(use parameter_list for those, and for a Rule). "
                               "Nothing was placed."}}
        args: dict[str, Any] = {
            "vertices": ",".join(f"{float(x):g},{float(y):g}" for x, y in vertices),
            "parameters": "|".join(f"{k}={v}" for k, v in (parameters or {}).items()),
            **fields,
        }
        if directive_x is not None:
            args["directive_x"] = f"{float(directive_x):g}"
        if directive_y is not None:
            args["directive_y"] = f"{float(directive_y):g}"
        if line_style is not None:
            args["line_style"] = str(int(line_style))
        if collapsed is not None:
            args["collapsed"] = "true" if collapsed else "false"
        if color is not None:
            args["color"] = str(int(color))
        if area_color is not None:
            args["area_color"] = str(int(area_color))
        bridge = get_bridge()
        return await bridge.send_command_async("generic.place_blanket", args)

    @mcp.tool()
    async def sch_set_draw_order(
        object_type: str,
        filter: str = "",
        to: str = "front",
    ) -> dict[str, Any]:
        """Bring matching objects on the active sheet to the front, or send
        them to the back. A sheet draws its objects in the order they were
        placed, so a new rectangle, image or blanket hides what is under it.

        Args:
            object_type: Schematic object type (see `obj_query`), e.g.
                "eBlanket". Only objects placed on the sheet itself have
                a draw order; pins, sheet entries and a part's parameters
                go with their owner.
            filter: Pipe-separated property=value conditions (AND logic),
                as `obj_query`. Empty = every object of the type.
            to: "front" (drawn over everything else) or "back" (drawn
                under everything else).

        Not undoable with Ctrl+Z; set it again to change it. Kept on save.

        Returns:
            ``matched``, ``moved``, ``objects_on_sheet`` and ``verified``
            (the matches read back at the front or back of the sheet).
        """
        if to not in ("front", "back"):
            return {"success": False, "error": {
                "code": "INVALID_PARAMS",
                "message": f"to is 'front' or 'back', not {to!r}. Nothing was moved."}}
        bad = filter_problem(filter)
        if bad:
            return bad_filter(bad, matched=0)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_draw_order",
            {"object_type": object_type, "filter": filter, "to": to},
        )

    @mcp.tool()
    async def sch_place_compile_mask(x1: float, y1: float, x2: float, y2: float,
                                     collapsed: bool | None = None) -> dict[str, Any]:
        """Place a compile mask on the active schematic: what it encloses
        is left out of the compile, netlist and ERC.

        Args:
            x1, y1, x2, y2: Corners in mils.
            collapsed: Draw it collapsed.
        """
        args = {"x1": f"{float(x1):g}", "y1": f"{float(y1):g}",
                "x2": f"{float(x2):g}", "y2": f"{float(y2):g}"}
        if collapsed is not None:
            args["collapsed"] = "true" if collapsed else "false"
        return await get_bridge().send_command_async("generic.place_compile_mask", args)

    @mcp.tool()
    async def sch_place_harness_connectors(
        connectors: list[dict[str, Any]], document_path: str = "",
    ) -> dict[str, Any]:
        """Put library parts on a harness wiring diagram as harness connectors.

        A part placed with sch_place_components lands on a .WirDoc as a
        plain component that harness wires cannot attach to. This copies
        the part into a harness connector instead: its graphics and models
        as drawn in the library, each pin as a harness pin, its designator
        and comment where the library puts them. The reply gives each
        pin's end, the point a harness wire must start or finish on.

        Args:
            connectors: [{lib_reference, library_path (.SchLib), designator,
                x, y (mils), rotation (0, 90, 180 or 270)}].
            document_path: The open .WirDoc. Empty uses the document in
                front. Anything other than a wiring diagram is refused.

        Returns:
            ``placed``, ``failed``, ``total`` and ``connectors`` [{designator,
            lib_reference, placed, problem, pin_ends [{pin, name, x, y}]}];
            ``libraries_unsaved`` as in sch_place_components.
        """
        ops: list[str] = []
        for c in connectors:
            ref = str(c.get("lib_reference", "")).strip()
            lib = str(c.get("library_path", "")).strip()
            rotation = int(c.get("rotation", 0) or 0)
            if not ref or not lib:
                return {"ok": False, "reason": "each connector needs lib_reference and library_path"}
            if rotation not in (0, 90, 180, 270):
                return {"ok": False, "reason": "rotation is 0, 90, 180 or 270"}
            if any(";" in v or "~~" in v for v in (ref, lib, str(c.get("designator", "")))):
                return {"ok": False, "reason": "names and paths cannot hold ';' or '~~'"}
            ops.append(f"lib_reference={ref};library_path={lib};"
                       f"designator={str(c.get('designator', '')).strip()};"
                       f"x={float(c.get('x', 0)):g};y={float(c.get('y', 0)):g};"
                       f"rotation={rotation}")
        if not ops:
            return {"ok": False, "reason": "connectors is empty"}
        params = {"connectors": "~~".join(ops)}
        if document_path.strip():
            params["path"] = document_path.strip()
        return await get_bridge().send_command_async("generic.place_harness_connectors", params)

    @mcp.tool()
    async def sch_place_harness_wires(
        document_path: str,
        wires: Optional[list[dict[str, Any]]] = None,
        splices: Optional[list[dict[str, Any]]] = None,
        connect: bool = True,
    ) -> dict[str, Any]:
        """Draw harness wires and splices on a harness wiring diagram.

        A wire runs through its points; start and finish it on a pin end
        (from sch_place_harness_connectors) or on a splice. Altium links a
        wire's ends to what they touch only when the diagram loads, so with
        ``connect`` the diagram is saved, closed and reopened afterwards
        and each wire's ends are read back.

        Args:
            document_path: The open .WirDoc.
            wires: [{points [[x, y], ...] (mils, two or more), name ("W1"),
                colour ("#RRGGBB"), colour_name (the wire colour code,
                e.g. "RD")}].
            splices: [{x, y, name ("SPL1")}].
            connect: Save and reopen the diagram, then read the ends back
                (default True). False leaves the ends unlinked until the
                diagram is next opened.

        Returns:
            ``placed``, ``failed``, ``total``, ``items`` [{kind, name,
            placed, problem}] and, with ``connect``, ``reload`` and
            ``connections`` [{wire, end1, end2}], an end reading
            "pin:J1-1" or "splice:SPL1", empty when it touches nothing.
        """
        path = document_path.strip()
        if not path.lower().endswith(".wirdoc"):
            return {"ok": False, "reason": "document_path is a .WirDoc"}
        wire_ops: list[str] = []
        for w in wires or []:
            points = w.get("points") or []
            try:
                flat = ",".join(f"{float(x):g},{float(y):g}" for x, y in points)
            except (TypeError, ValueError):
                return {"ok": False, "reason": "points are [x, y] pairs"}
            if len(points) < 2:
                return {"ok": False, "reason": "a wire needs two points or more"}
            fields = [f"points={flat}"]
            for key in ("name", "colour", "colour_name"):
                value = str(w.get(key, "")).strip()
                if ";" in value or "~~" in value:
                    return {"ok": False, "reason": f"{key} cannot hold ';' or '~~'"}
                if value:
                    fields.append(f"{key}={value}")
            wire_ops.append(";".join(fields))
        splice_ops: list[str] = []
        for s in splices or []:
            name = str(s.get("name", "")).strip()
            if ";" in name or "~~" in name:
                return {"ok": False, "reason": "name cannot hold ';' or '~~'"}
            splice_ops.append(f"x={float(s.get('x', 0)):g};y={float(s.get('y', 0)):g};name={name}")
        if not wire_ops and not splice_ops:
            return {"ok": False, "reason": "give wires or splices"}
        bridge = get_bridge()
        out = await bridge.send_command_async("generic.place_harness_wires", {
            "path": path, "wires": "~~".join(wire_ops), "splices": "~~".join(splice_ops)})
        if not connect or not isinstance(out, dict) or not out.get("placed"):
            return out
        out["reload"] = await _reload_sheet(path, True)
        if not out["reload"].get("ok"):
            return out
        harness = await bridge.send_command_async("generic.get_harness", {"path": path})
        out["connections"] = [{"wire": w.get("name", ""), "end1": w.get("end1", ""),
                               "end2": w.get("end2", "")}
                              for w in (harness or {}).get("wires", [])]
        return out

    @mcp.tool()
    async def sch_get_harness(document_path: str = "", limit: int = 500) -> dict[str, Any]:
        """Read a harness wiring diagram (.WirDoc): every wire and what it joins.

        Lists the harness objects by kind and name (components, pins such
        as "P1-1", splices, cables, twists, shields, wire labels,
        no-connects) and each wire with its points, its colours, what its
        two ends meet and the splices, labels, shields, twists and cables
        it belongs to. Objects Altium names only by position (twists,
        shields) get one running number in document order: "shield1",
        "twist2".

        Args:
            document_path: The open .WirDoc. Empty reads the document in
                front.
            limit: The most wires to list (default 500).

        Returns:
            ``document``, ``wire_count``, ``wires_listed``, ``truncated``,
            ``objects`` [{kind, name}] and ``wires`` [{name, points (mils),
            colours (primary, secondary, tertiary, border names and the
            same as #RRGGBB), end1, end2 ("pin:P1-1", "splice:SPL1",
            "no_connect:Nc1", empty when unconnected), splices, labels,
            shields, twists, cables}].
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params = {"limit": str(int(limit))}
        if document_path.strip():
            params["path"] = document_path.strip()
        return await get_bridge().send_command_async("generic.get_harness", params)

    @mcp.tool()
    async def sch_get_active_net(document_path: str = "", route: str = "auto",
                                 compile: bool = False) -> dict[str, Any]:
        """Read the compiled net of the net label, port, power port or wire selected on a sheet.

        The first selected object of those four kinds is looked up in the
        compiled netlist of the sheet's project, so a wire answers with
        its net too. Nothing is written.

        Args:
            document_path: The open .SchDoc. Empty reads the sheet in front.
            route: "auto" (default), "getnet" (one lookup by handle; no
                net labels) or "lines" (walks the sheet's nets).
            compile: Compile the project first (skipped while unchanged).

        Returns:
            ``net`` ("<none>" when nothing is selected, "" when the
            netlist has none for it: compile first), ``kind``, ``text``,
            ``x``, ``y`` (mils), ``sheet``, ``project``, ``route`` (the
            one that answered), ``compiled``, ``found``, ``ms``.
        """
        route = route.strip().lower() or "auto"
        if route not in ("auto", "getnet", "lines"):
            return {"ok": False, "reason": "route is auto, getnet or lines"}
        params = {"route": route}
        if document_path.strip():
            params["path"] = document_path.strip()
        if compile:
            params["compile"] = "true"
        return await get_bridge().send_command_async("generic.get_active_net", params)

    @mcp.tool()
    async def sch_get_blankets() -> dict[str, Any]:
        """List the blankets on the active schematic sheet.

        Returns:
            ``blankets``: each with ``vertices`` ("x,y;x,y;..." in mils), its
            box (x1, y1, x2, y2), ``line_style``, ``collapsed`` and the
            ``directives`` inside it or on its edge (``owner`` "blanket" or
            "sheet").
            ``coverage``: per blanket, from the last compile, the ``nets``
            and ``sheet_symbols`` it covers. ``compiled`` false: the sheet
            is not in the focused project.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("generic.get_blankets", {})

    @mcp.tool()
    async def sch_place_image(
        image_path: str,
        x: float,
        y: float,
        width: float = 500,
        height: float = 500,
    ) -> dict[str, Any]:
        """Place an image/logo on the active schematic.

        Args:
            image_path: Full path to the image file (BMP, JPG, PNG, etc.)
            x: X coordinate in mils (bottom-left corner)
            y: Y coordinate in mils (bottom-left corner)
            width: Image width in mils (default 500)
            height: Image height in mils (default 500)

        Returns:
            Dictionary confirming placement with path and dimensions
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "generic.place_image",
            {
                "image_path": image_path,
                "x": str(x),
                "y": str(y),
                "width": str(width),
                "height": str(height),
            },
        )
        return result

    @mcp.tool()
    async def proj_replace_component(
        designator: str,
        new_lib_ref: str = "",
        new_library: str = "",
        library_path: str = "",
        allow_pin_changes: bool = False,
        design_item_id: str = "",
        vault: str = "",
        lib_identifier_kind: Optional[int] = None,
        all_parts: bool = False,
        dry_run: bool = False,
        keep_parameters: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Replace a part on the active sheet with another library part.

        With ``library_path`` (a .SchLib) the symbol itself is swapped: the
        new symbol goes where the old one is, every pin's connection point
        is compared, and only then is the old part removed. The designator
        and UniqueId carry over, so the board keeps its link. A pin that
        would move or disappear refuses the swap with nothing changed
        (``PIN_MISMATCH``), unless ``allow_pin_changes``.

        Given a Design Item ID the part is swapped the same way for that
        Workspace (managed) item, loaded as sch_place_vault_components
        loads one, with its own parameters and revision; ``linked`` says
        it reads back its Workspace link.

        Without ``library_path`` only the library link changes
        (LibReference, DesignItemId, library name); the symbol, pins and
        graphics on the sheet stay the old part's, and the reply says
        ``symbol_replaced: false``.

        Args:
            designator: Component designator to replace (e.g., "U1", "R3")
            new_lib_ref: New library reference / component name
            new_library: New source library name for the relink (optional,
                keeps current if empty)
            library_path: .SchLib holding ``new_lib_ref``; swaps the symbol.
            allow_pin_changes: Swap even when pins move or disappear; the
                wires on those pins are then left unconnected.
            design_item_id: A Workspace item to swap the part for, with
                its revision ("CMP-001-00012-3"), to move a part to it.
            vault: The Workspace name; usually read off managed parts on
                an open sheet. If refused, ask the user, don't invent it.
            lib_identifier_kind: Load kind, default 4 (VaultName).
            all_parts: Swap every part of a multi-part device, on all
                sheets of the focused project. All are compared first, and
                none is swapped if a pin of any would move.
            dry_run: Change nothing; the reply has the pins, parameters and
                links as after a swap. Needs ``library_path`` or a Design
                Item ID.
            keep_parameters: With ``library_path``, names of the old part's
                parameters to carry over where the new symbol has none of
                that name. Its own values are never written over. Do not
                keep order codes of a different device.

        Returns:
            ``symbol_replaced``, and with ``all_parts`` one entry per
            symbol in ``parts``. After a swap: ``old_design_item_id``,
            ``old_revision_guid``, ``pins_kept``,
            ``pins_missing``, ``pins_moved``, ``pins_added``,
            ``parameters_not_on_new_symbol`` (old parameters the new
            symbol lacks, not copied), ``parameters_kept``,
            ``parameters_changed`` (``name``, ``old``, ``new``: both have
            it, the new symbol's value is used), ``unique_id_kept``, and the new
            part's Design Item ID, ``vault_guid``, ``item_guid``,
            ``revision_guid`` and ``linked``; ``libraries_unsaved`` as
            in sch_place_components.
        """
        if not new_lib_ref and not design_item_id:
            return {"ok": False, "reason": "give new_lib_ref, or design_item_id "
                    "for a Workspace item; nothing was changed"}
        if design_item_id and library_path:
            return {"ok": False, "reason": "give library_path or design_item_id, "
                    "not both; nothing was changed"}
        if (all_parts or dry_run) and not (design_item_id or library_path):
            return {"ok": False, "reason": "all_parts and dry_run compare symbols, "
                    "so they need library_path or design_item_id; "
                    "nothing was changed"}
        keep = [str(n).strip() for n in (keep_parameters or []) if str(n).strip()]
        if keep and not library_path:
            return {"ok": False, "reason": "keep_parameters goes with library_path: "
                    "a Workspace item brings its own; nothing was changed"}
        if any(";" in n for n in keep):
            return {"ok": False, "reason": "a name in keep_parameters cannot hold "
                    "a semicolon; nothing was changed"}
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if new_lib_ref:
            params["new_lib_ref"] = new_lib_ref
        if new_library:
            params["new_library"] = new_library
        if design_item_id:
            params["design_item_id"] = design_item_id
            params["allow_pin_changes"] = "true" if allow_pin_changes else "false"
            if vault:
                params["vault"] = vault
            if lib_identifier_kind is not None:
                params["lib_identifier_kind"] = str(int(lib_identifier_kind))
        if library_path:
            params["library_path"] = library_path
            params["allow_pin_changes"] = "true" if allow_pin_changes else "false"
            if keep:
                params["keep_parameters"] = ";" + ";".join(keep) + ";"
        if all_parts:
            from .part_swap import swap_every_part
            return await swap_every_part(bridge, params, dry_run)
        if dry_run:
            params["dry_run"] = "true"
        result = await bridge.send_command_async(
            "generic.replace_component", params
        )
        return result

    @mcp.tool()
    async def sch_relink_components(
        designators: list[str],
        library_path: str = "",
        lib_ref: str = "",
        dblib_table: str = "",
        dblib_key: str = "",
        footprint: str = "",
        footprint_library: str = "",
        sheet_path: str = "",
        all_sheets: bool = False,
        dry_run: bool = False,
        verify: bool = True,
    ) -> dict[str, Any]:
        """Point placed parts at another library, without Altium's dialog.

        The kind follows ``library_path``: a .SchLib or .IntLib links the
        symbol (``lib_ref``) from that file; a .DbLib links a database row
        (``dblib_table`` and ``dblib_key``, the row's key). ``footprint``
        and ``footprint_library`` repoint the current footprint model.
        Only the link changes: the symbol drawn on the sheet stays until
        Altium updates from the library (``app_update_from_libraries``);
        ``proj_replace_component`` swaps the symbol itself.

        Checked FIRST, so nothing changes on a bad target: a SchLib/IntLib
        given by full path must contain ``lib_ref``; the DbLib key must
        pick out one row, with the whole table read (else
        ``DBLIB_KEY_NOT_UNIQUE``), and that row's symbol and footprint
        fill ``lib_ref`` and
        ``footprint`` when they are not given. Every part is read back:
        ``parts`` has each one's link ``before`` and ``after``, and a
        field that did not take is named in ``not_applied``.

        Args:
            designators: the parts to relink, e.g. ["R1", "R2"].
            library_path: target .SchLib, .IntLib or .DbLib (full path to
                verify; a bare file name is written without checking).
            lib_ref: the symbol name in that library.
            dblib_table: DbLib table.
            dblib_key: the row's key, which becomes the Design Item ID.
            footprint: footprint name for the current footprint model.
            footprint_library: .PcbLib the footprint model points at.
            sheet_path: open .SchDoc; empty = the focused sheet.
            all_sheets: every open schematic of the focused project;
                ``sheets_not_open`` names the ones not looked at.
            dry_run: write nothing; ``after`` is the link each part would
                get, ``would_change`` how many differ.
            verify: check the target before writing (default True).
        """
        import os

        names = [d.strip() for d in (designators or []) if str(d).strip()]
        if not names:
            return {"success": False, "error": "MISSING_PARAM",
                    "reason": "designators is required"}
        if any("," in d for d in names):
            return {"success": False, "error": "BAD_PARAM",
                    "reason": "a designator cannot contain a comma"}
        ext = os.path.splitext(library_path)[1].lower()
        kind = {".schlib": "schlib", ".intlib": "intlib",
                ".dblib": "dblib"}.get(ext, "")
        if library_path and not kind:
            return {"success": False, "error": "BAD_PARAM",
                    "reason": "library_path must be a .SchLib, .IntLib or "
                              ".DbLib"}
        if kind == "dblib" and not (dblib_table and dblib_key):
            return {"success": False, "error": "MISSING_PARAM",
                    "reason": "a .DbLib link needs dblib_table and dblib_key"}
        bridge = get_bridge()
        row = None
        if kind == "dblib" and verify and os.path.isabs(library_path):
            row = await bridge.send_command_async(
                "library.get_dblib_record",
                {"library_path": library_path, "table": dblib_table,
                 "key": dblib_key}, timeout=120.0)
            if not (isinstance(row, dict) and row.get("found")):
                return {"success": False, "error": "DBLIB_ROW_NOT_FOUND",
                        "reason": (f"{dblib_key!r} is not a row of "
                                   f"{dblib_table!r} in {library_path}; "
                                   f"nothing was changed"),
                        "lookup": row}
            # The part would link to whichever row Altium found first: with
            # the key on several rows, or the table not read to its end,
            # that row is not known.
            rows_found, read_all = row.get("match_count"), row.get("scan_capped") is not True
            if rows_found != 1 or not read_all:
                why = (f"{rows_found} rows have it" if read_all
                       else "the lookup stopped before the end of the table")
                return {"success": False, "error": "DBLIB_KEY_NOT_UNIQUE",
                        "reason": f"{dblib_key!r} in {dblib_table!r}: {why}; nothing "
                                  "was changed", "lookup": row}
            lib_ref = lib_ref or str(row.get("symbol_ref") or "")
            prints = row.get("footprints") or []
            if not footprint and prints:
                footprint = str(prints[0].get("ref") or "")
                footprint_library = footprint_library or str(
                    prints[0].get("library") or "")
        params = {
            "designators": ",".join(names), "kind": kind,
            "library": library_path, "lib_ref": lib_ref,
            "design_item_id": dblib_key if kind == "dblib" else "",
            "table": dblib_table, "footprint": footprint,
            "footprint_library": footprint_library,
            "verify": "true" if verify else "false",
            "dry_run": "true" if dry_run else "false",
        }
        sheets = [sheet_path] if sheet_path else [""]
        if all_sheets:
            docs = await bridge.send_command_async("project.get_documents", {})
            docs = docs.get("documents", docs) if isinstance(docs, dict) else docs
            sheets = [d.get("file_path") for d in (docs or [])
                      if isinstance(d, dict)
                      and str(d.get("document_kind", "")).upper() == "SCH"]
        replies, found = [], set()
        for sheet in sheets:
            try:
                reply = await bridge.send_command_async(
                    "generic.relink_components",
                    {**params, "sheet_path": sheet or ""})
            except Exception as exc:                 # noqa: BLE001
                if not all_sheets:
                    raise
                reply = {"success": False, "sheet_path": sheet,
                         "error": getattr(exc, "code", type(exc).__name__),
                         "reason": str(exc)}
            replies.append(reply)
            for part in (reply or {}).get("parts", []) or []:
                found.add(part.get("designator"))
                if dry_run and isinstance(part.get("before"), dict):
                    # The script writes nothing and reads the part again, so
                    # its ``after`` was the link as it is.
                    part["after"] = _relinked(part["before"], params)
        # A sheet that is not open was not looked at. With every part found
        # on the open ones that is no failure, but it is said: a multi-part
        # symbol can have another of its parts there.
        closed = [r.get("sheet_path") for r in replies
                  if r.get("error") == "SHEET_NOT_OPEN"] if all_sheets else []
        all_found = not [d for d in names if d not in found]
        out = {
            "success": bool(found) and all(
                r.get("success") or (all_found and r.get("error") == "SHEET_NOT_OPEN"
                                     and all_sheets) for r in replies),
            "dry_run": dry_run, "kind": kind or None,
            "lib_ref": lib_ref or None, "footprint": footprint or None,
            "matched": sum(int(r.get("matched", 0)) for r in replies),
            "changed": sum(int(r.get("changed", 0)) for r in replies),
            "failed": sum(int(r.get("failed", 0)) for r in replies),
            "footprint_models_added": sum(
                int(r.get("footprint_models_added", 0)) for r in replies),
            "not_found": [d for d in names if d not in found],
            "sheets": replies if all_sheets else None,
            "parts": [p for r in replies for p in (r.get("parts") or [])],
        }
        if row is not None:
            out["dblib_row"] = {k: row.get(k) for k in
                                ("symbol_ref", "symbol_library", "footprints")}
        if dry_run:
            out["would_change"] = sum(
                1 for p in out["parts"]
                if isinstance(p.get("before"), dict) and p["before"] != p.get("after"))
        if closed:
            out["sheets_not_open"] = closed
        if not dry_run and out["changed"]:
            out["next_step"] = ("the link changed; app_update_from_libraries "
                                "brings the sheet's symbol and parameters "
                                "in line with it")
        return out

    @mcp.tool()
    async def sch_clear_source_library(
        sheet_path: str = "",
        designators: Optional[list[str]] = None,
        clear_source_library: bool = True,
        sync_design_item_id: bool = True,
    ) -> dict[str, Any]:
        """Unpin placed schematic components from a stale source library.

        After a library is renamed or moved, placed parts still point at it
        (``SourceLibraryName``, ``DesignItemId``) and show ``<Not Found>``.
        This clears the first and sets the second to LibReference, so
        Altium re-matches from the Available Libraries. DesignItemId is a
        property, not a parameter (for one part: ``obj_modify``).

        Args:
            sheet_path: absolute .SchDoc path; empty = the focused
                sheet. For a whole project, call once per sheet (see
                proj_list_documents).
            designators: restrict to these designators (whole-string,
                case-sensitive); None/empty = every component on the
                sheet.
            clear_source_library: clear ``SourceLibraryName``.
            sync_design_item_id: set ``DesignItemId`` = LibReference
                where they differ.

        Returns:
            {"total": inspected, "cleared_source_library": n,
             "synced_design_item_id": n}.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "sheet_path": sheet_path,
            "clear_source_library": "true" if clear_source_library else "false",
            "sync_design_item_id": "true" if sync_design_item_id else "false",
        }
        if designators:
            # The list rides a comma-separated field; a designator
            # containing a comma would arrive as two designators, and a
            # fragment like 'R1' can match a real component. Refuse
            # rather than strip: stripping can produce a different
            # valid designator.
            bad = [d for d in designators if "," in str(d)]
            if bad:
                return {"ok": False, "reason":
                        f"designators {bad} contain a comma, which is "
                        "the wire-format separator; fragments could "
                        "match other components, so the call is refused"}
            params["designators"] = ",".join(designators)
        return await bridge.send_command_async(
            "generic.clear_sch_source_library", params
        )

    @mcp.tool()
    async def sch_get_constraint_groups() -> dict[str, Any]:
        """Enumerate IDocument.DM_ConstraintGroups on the active schematic.

        FPGA-style pin and timing constraints attached to the document.

        Returns:
            Dict with groups (list of {target_kind, target_id,
            constraint_count, constraints[{kind, data}, ...]}) and count.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.get_constraint_groups", {}
        )

    @mcp.tool()
    async def sch_place_harness_connector(
        x: float,
        y: float,
        width: float = 500,
        height: float = 800,
        harness_type: str = "",
        entries: Optional[list[str]] = None,
        entry_side: str = "left",
        entry_pitch: float = 100,
    ) -> dict[str, Any]:
        """Place a harness connector on the active schematic sheet, with
        its entries.

        Draw the signal harness from it with sch_place_signal_harness.
        Move a placed one with obj_modify Location.X / Location.Y on
        eHarnessConnector: its entries go with it. eHarnessEntry and
        eSignalHarness are obj_query / obj_delete types.

        Args:
            x, y: Top-left corner in mils; the body hangs below it.
            width, height: Connector rectangle size in mils.
            harness_type: Named harness type (optional).
            entries: Entry names, top to bottom (e.g. ["USB+", "USB-"]).
            entry_side: "left", "right", "top" or "bottom".
            entry_pitch: mils from the top to the first entry and between
                entries; keep the height long enough for them.

        Returns:
            Dict with success, x, y, width, height, harness_type,
            ``entries`` as read back and ``entries_placed`` (those at the
            side and distance asked).
        """
        side = (entry_side or "left").strip().lower()
        if side not in ("left", "right", "top", "bottom"):
            return {"ok": False, "success": False,
                    "reason": "entry_side is left, right, top or bottom"}
        names = [str(n).strip() for n in (entries or []) if str(n).strip()]
        if any(";" in n for n in names):
            return {"ok": False, "success": False,
                    "reason": "an entry name cannot hold ';'"}
        if entry_pitch <= 0:
            return {"ok": False, "success": False,
                    "reason": "entry_pitch must be above 0"}
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x": str(x), "y": str(y),
            "width": str(width), "height": str(height),
        }
        if harness_type:
            params["harness_type"] = harness_type
        if names:
            params["entries"] = ";".join(names)
            params["entry_side"] = side
            params["entry_pitch"] = format_length(entry_pitch)
        return await bridge.send_command_async(
            "generic.place_harness_connector", params
        )

    @mcp.tool()
    async def sch_place_signal_harness(
        vertices: list[list[float]],
    ) -> dict[str, Any]:
        """Draw a signal harness on the active sheet: the thick line that
        carries a harness from a harness connector or harness port to a
        sheet entry. Its ends must meet those objects' connection points.

        Args:
            vertices: [[x, y], ...] in mils, two points or more.

        Returns:
            ``success`` (every vertex read back), ``vertices``, ``asked``.
        """
        points = []
        for v in vertices or []:
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                return {"ok": False, "success": False,
                        "reason": "each vertex is [x, y] in mils"}
            points.append(f"{format_length(v[0])},{format_length(v[1])}")
        if len(points) < 2:
            return {"ok": False, "success": False,
                    "reason": "a signal harness needs two points or more"}
        return await get_bridge().send_command_async(
            "generic.place_signal_harness", {"vertices": ",".join(points)})

    @mcp.tool()
    async def sch_place_cross_sheet_connector(
        x: float,
        y: float,
        net: str = "",
        side: str = "",
    ) -> dict[str, Any]:
        """Place a cross-sheet connector (off-sheet port) on the active sheet.

        Connects to the same net name on another sheet.

        Args:
            x, y: Connector location in mils.
            net: Net name the connector binds to.
            side: "left" or "right" orientation (optional).

        Returns:
            Dict with success, x, y, net.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"x": str(x), "y": str(y)}
        if net:
            params["net"] = net
        if side:
            params["side"] = side
        return await bridge.send_command_async(
            "generic.place_cross_sheet_connector", params
        )

    @mcp.tool()
    async def sch_place_text_frame(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        text: str,
        align: str = "left",
        font_id: int = 0,
        fill: str = "",
        border_color: str = "",
        text_color: str = "",
        show_border: Optional[bool] = None,
        text_margin: Optional[float] = None,
        word_wrap: Optional[bool] = None,
        clip_to_rect: Optional[bool] = None,
        typed_breaks: bool = True,
    ) -> dict[str, Any]:
        """Place a multi-line text frame (note block) on the active sheet.

        A text frame is a bordered rectangle that word-wraps a block of
        text. A newline becomes Altium's own line break; a text with no
        newline may type ``\\n`` for one instead. The style is set before
        the frame is placed, so a table of filled cells needs no search
        and restyle afterwards. AD 23.3.1 drops a ``~`` from a text frame
        when the sheet is next loaded from its file (AD 26.12 keeps it):
        the reply says so (``tilde``).

        Args:
            x1, y1, x2, y2: The two rectangle corners in mils.
            text: Frame contents.
            align: Horizontal alignment "left", "center", or "right".
            font_id: The frame's font. 0 takes the font the sheet's text
                frames already use, else its net labels' font.
            fill: "#RRGGBB" fills the frame with that colour; empty leaves
                it unfilled.
            border_color, text_color: "#RRGGBB"; empty keeps the default.
            show_border, word_wrap, clip_to_rect: None keeps the default
                (all three on).
            text_margin: Gap between border and text in mils; None keeps
                the default.
            typed_breaks: False keeps a typed ``\\n`` as text, as in the
                path ``C:\\new``.

        Returns:
            The placement: the frame's corners, the ``font_id`` it got and
            ``style`` read back off the frame (colours as "#RRGGBB").
        """
        params: dict[str, Any] = {
            "x1": _mils(x1),
            "y1": _mils(y1),
            "x2": _mils(x2),
            "y2": _mils(y2),
            "text": typed_line_breaks(text, typed_breaks),
            "align": align,
            "font_id": str(int(font_id)),
        }
        for key, value in (("area_color", fill), ("color", border_color),
                           ("text_color", text_color)):
            if value.strip():
                bgr = _hex_to_bgr(value)
                if bgr is None:
                    return {"ok": False, "reason": f"{value!r} is not #RRGGBB"}
                params[key] = str(bgr)
        for key, flag in (("show_border", show_border), ("word_wrap", word_wrap),
                          ("clip_to_rect", clip_to_rect)):
            if flag is not None:
                params[key] = "true" if flag else "false"
        if text_margin is not None:
            if text_margin < 0:
                return {"ok": False, "reason": "text_margin is 0 or more"}
            params["text_margin"] = _mils(text_margin)
        reply = await get_bridge().send_command_async(
            "generic.place_text_frame", params)
        style = reply.get("style") if isinstance(reply, dict) else None
        if isinstance(style, dict):
            for key in ("area_color", "color", "text_color"):
                if key in style:
                    style[key + "_bgr"] = style[key]
                    style[key] = _bgr_to_hex(style[key])
        if isinstance(reply, dict) and "~" in text:
            reply["tilde"] = (
                "the text holds '~'. It shows and reads back now. AD 23.3.1 "
                "saved it as '~~' and dropped it when the sheet was loaded "
                "from its file again: 'within ~10 mm' came back as 'within "
                "10 mm'. AD 26.12 keeps it. On an older Altium, write the "
                "word instead ('about', 'approx.')")
        return reply

    @mcp.tool()
    async def sch_generate_toc(
        x1: float = 200,
        y1: float = 200,
        x2: float = 2400,
        y2: float = 1800,
        title: str = "Table of Contents",
        project_path: Optional[str] = None,
    ) -> dict[str, Any]:
        """Place a table-of-contents note listing every schematic sheet.

        Reads the project's document list, keeps the .SchDoc sheets in
        project order, and drops a numbered text frame on the active sheet.
        Run it on a dedicated cover/index sheet. Re-running does not remove a
        prior frame, delete the old one first if you regenerate.

        Args:
            x1, y1, x2, y2: Frame corners in mils (default a tall left box).
            title: Heading line above the list.
            project_path: Optional project; uses active if omitted.

        Returns:
            Dict with sheet_count and the placement result, or an error if
            no schematic sheets were found.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if project_path:
            params["project_path"] = project_path
        docs = await bridge.send_command_async("project.get_documents", params)
        if isinstance(docs, dict):
            docs = docs.get("documents", docs.get("items", []))
        if not isinstance(docs, list):
            docs = []

        sheets = [
            d for d in docs
            if str(d.get("file_name", "")).lower().endswith(".schdoc")
        ]
        if not sheets:
            return {"success": False, "error": "no .SchDoc sheets found in project"}

        lines = [title, ""]
        for i, d in enumerate(sheets, start=1):
            name = str(d.get("file_name", "")).strip()
            if name.lower().endswith(".schdoc"):
                name = name[: -len(".SchDoc")]
            lines.append(f"{i}. {name}")
        text = "\n".join(lines)

        result = await bridge.send_command_async(
            "generic.place_text_frame",
            {
                "x1": str(x1), "y1": str(y1), "x2": str(x2), "y2": str(y2),
                "text": text, "align": "left",
            },
        )
        if isinstance(result, dict):
            result["sheet_count"] = len(sheets)
        return result

    @mcp.tool()
    async def sch_set_net_tie(
        designator: str,
        mode: str = "nobom",
    ) -> dict[str, Any]:
        """Mark a placed schematic component as a net tie.

        Joins the nets on its pins while keeping them separate nets, so
        ERC and DRC accept the join. Sets the part's ComponentKind.

        Args:
            designator: Component to convert (e.g. "NT1").
            mode: "nobom" (default, hidden from BOM, kept through sync) or
                "bom" (appears in the BOM).

        Returns:
            {"designator", "component_kind"} or NOT_FOUND.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_net_tie",
            {"designator": designator, "mode": mode},
        )

    @mcp.tool()
    async def sch_increment_designators(
        delta: int,
        prefix: str = "",
    ) -> dict[str, Any]:
        """Offset the trailing number of schematic designators by a delta.

        Adds ``delta`` to the numeric suffix of every component designator
        on the active sheet (delta=100 turns R5 into R105), optionally
        only those with a prefix.

        Args:
            delta: Non-zero integer added to each designator's number.
            prefix: If set (e.g. "R"), only designators with this letter
                prefix are changed.

        Returns:
            Dict with success, modified (count), delta.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"delta": str(delta)}
        if prefix:
            params["prefix"] = prefix
        return await bridge.send_command_async(
            "generic.increment_designators", params
        )

    @mcp.tool()
    async def sch_toggle_pin_visibility(
        designator: str = "",
        show_name: Optional[bool] = None,
        show_designator: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Show or hide pin name / designator labels on schematic symbols.

        Targets a single component (by ``designator``) or every component
        on the active sheet when ``designator`` is empty. Provide
        ``show_name`` and/or ``show_designator`` to set those flags; omit a
        flag to leave it unchanged.

        Args:
            designator: Component to target, or "" for all components.
            show_name: True/False to set pin-name visibility (optional).
            show_designator: True/False to set pin-designator visibility.

        Returns:
            Dict with success and pins_modified (count).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if designator:
            params["designator"] = designator
        if show_name is not None:
            params["show_name"] = "true" if show_name else "false"
        if show_designator is not None:
            params["show_designator"] = "true" if show_designator else "false"
        return await bridge.send_command_async(
            "generic.toggle_pin_visibility", params
        )

    @mcp.tool()
    async def sch_set_component_part_id(
        designator: str,
        part_id: int,
        location_x: float | None = None,
        location_y: float | None = None,
    ) -> dict[str, Any]:
        """Switch the active sub-part on a multi-part schematic component.

        Sets which gate (U1A, U1B, ...) a symbol shows; IDs are 1-based.
        Every gate of a device shares the designator (and unique id), so
        when it names several symbols, pass the location of the one you
        mean: without it the call refuses and lists the candidates with
        their locations and part ids.

        Args:
            designator: Component reference (e.g., "U1").
            part_id: Sub-part index, 1-based (1=A, 2=B, ...). A value
                above PartCount is accepted by Altium and does not take,
                so the result is read back and a mismatch is reported.
            location_x: Symbol X in mils, to choose one of several.
            location_y: Symbol Y in mils, to choose one of several.

        Returns:
            Dict with success, designator, part_id, the location written,
            ``changed`` (always 1, the one symbol written) and
            ``same_designator`` (how many carry it). On ambiguity,
            an AMBIGUOUS_DESIGNATOR error carrying `candidates`.
        """
        bridge = get_bridge()
        params: dict[str, str] = {
            "designator": designator, "part_id": str(part_id)}
        if location_x is not None:
            params["location_x"] = format_length(location_x)
        if location_y is not None:
            params["location_y"] = format_length(location_y)
        return await bridge.send_command_async(
            "generic.set_component_part_id", params,
        )

    @mcp.tool()
    async def sch_set_component_unique_id(
        designator: str,
        unique_id: str,
    ) -> dict[str, Any]:
        """Set UniqueId on every placed symbol with this designator.

        The gates of a multi-part device are one package only when they
        share UniqueId. Every matching symbol is stamped and read back;
        if any kept its old id the call fails and names it.

        Args:
            designator: Component reference as drawn (e.g. "U_COMP2B").
            unique_id: Target UniqueId, usually copied from the A unit.

        Returns:
            Dict with success, designator, unique_id, symbols_written,
            symbols_found, and per-symbol locations with the id each
            reads back.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.set_component_unique_id",
            {"designator": designator, "unique_id": unique_id},
        )

    @mcp.tool()
    async def sch_replicate_component(
        designator: str,
        part_id: int = 0,
        x: Optional[int] = None,
        y: Optional[int] = None,
        new_designator: str = "",
    ) -> dict[str, Any]:
        """Copy a placed schematic part and share the master's UniqueId.

        The gates of a multi-part device are one package only when they
        share UniqueId; the copy keeps the source's (written before it is
        placed, the only way it sticks). Optionally switches the part id
        and moves it.

        Args:
            designator: Source instance to copy (e.g. "U8").
            part_id: 1-based CurrentPartID for the copy. 0 = keep source.
            x, y: Placement in mils. Omit both to leave the replica
                where Replicate dropped it.
            new_designator: Designator for the copy. Empty keeps the
                source designator (required for multi-part packing).

        Returns:
            Dict with success, source/copy UniqueIds, part_id, and
            ``shared`` (true when the copy kept the master's UniqueId).
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"designator": designator}
        if part_id >= 1:
            params["part_id"] = str(part_id)
        if x is not None:
            params["x"] = str(x)
        if y is not None:
            params["y"] = str(y)
        if new_designator:
            params["new_designator"] = new_designator
        return await bridge.send_command_async(
            "generic.replicate_sch_component",
            params,
        )

    @mcp.tool()
    async def sch_place_probe(
        x: float,
        y: float,
        net_name: str = "",
        probe_method: str = "probed_nets_only",
        name: str = "",
    ) -> dict[str, Any]:
        """Place a simulation voltage probe on the active schematic.

        The probe measures the voltage of the net under it, so place it
        on a wire. It is the probe Altium's Place > Probes > Voltage
        makes: a simulation run reports and plots it, and
        sim_get_probes lists it with the node it resolved to.

        Args:
            x, y: Probe location in mils, on a wire.
            net_name: Echoed back; the net comes from the wire.
            probe_method: Echoed back.
            name: A name shown instead of the net's (ProbeCustomName).

        Returns:
            Dict with success, x, y, net_name, name, measures.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.place_probe",
            {
                "x": str(x), "y": str(y),
                "net_name": net_name,
                "probe_method": probe_method,
                "name": name,
            },
        )

    @mcp.tool()
    async def sch_add_datafile_link(
        designator: str,
        file_path: str,
        kind: str = "",
    ) -> dict[str, Any]:
        """Attach a datafile link to a component's current implementation.

        E.g. an IBIS or simulation model file.

        Args:
            designator: Component reference (e.g., "U1").
            file_path: Full path to the file being linked.
            kind: Optional implementation-specific type
                (e.g., "SimModel", "IBIS").

        Returns:
            Dict with success, designator, file_path.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "designator": designator,
            "file_path": file_path,
        }
        if kind:
            params["kind"] = kind
        return await bridge.send_command_async(
            "generic.add_datafile_link", params
        )

    # --------------------------------------------------------------
    # Batch tools using the '~~'-separator format.
    # --------------------------------------------------------------

    @mcp.tool()
    async def obj_batch_create(
        operations: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Create many schematic objects in ONE call (obj_create items).

        What ``obj_create(items=[...])`` runs, kept under this name for
        callers that use it.

        One Altium transaction for the whole list.

        Args:
            operations: List of create dicts, each with:
                - scope: "active_doc" (default), the only scope a
                  create takes; any other is refused.
                - object_type: Altium type name (e.g. "eNetLabel",
                  "eJunction", "eNoERC").
                - properties: pipe-separated ``Name=Value`` list, same
                  format as ``obj_create`` accepts. A value may contain
                  ';' but not '|' or '~~'.
                - container: "document" (default) or "component" (for
                  library-symbol contents when a lib is active).

        Example, drop 3 net labels in one call:
            obj_batch_create(operations=[
                {"object_type": "eNetLabel",
                 "properties": "Text=VCC|Location.X=100|Location.Y=200"},
                {"object_type": "eNetLabel",
                 "properties": "Text=GND|Location.X=100|Location.Y=400"},
                {"object_type": "eNetLabel",
                 "properties": "Text=SCK|Location.X=300|Location.Y=200"},
            ])

        Returns:
            Dict with created, failed, total counts and indexed failures,
            and property_problems: items placed with a property that was
            not written. Known unsupported properties (IsHidden on anything but pins,
            parameters, designators and sheet names; Text on a type without
            it, such as eParameterSet or eWire) reject that item before
            registration.
            Its failure includes reason UNSUPPORTED_PROPERTY, property and
            object_type. Other valid items still run.
        """
        op_strs: list[str] = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, created=0)
            if scope != "active_doc":
                return {"ok": False, "error": "SCOPE_NOT_SUPPORTED",
                        "reason": f"operations[{i}].scope is {scope!r}; a "
                        "create goes on the document in front, so bring "
                        "that sheet forward first. Nothing was sent.",
                        "created": 0}
            obj_type = op.get("object_type", "")
            props = op.get("properties", "")
            container = op.get("container", "")
            if not obj_type:
                return {"ok": False, "reason": f"operations[{i}] needs "
                        "object_type; nothing was sent", "created": 0}
            # properties goes LAST and the script reads everything after
            # ';properties=', so a value may hold ';' (Text=first;second),
            # as set does in obj_batch_modify. The other fields cannot,
            # and nothing can hold '~~'; same refusal as there.
            for field, value, delims in (("object_type", obj_type, (";", "~~")),
                                         ("container", container, (";", "~~")),
                                         ("properties", props, ("~~",))):
                hit = [d for d in delims if d in str(value)]
                if hit:
                    return {"ok": False, "reason":
                            f"operations[{i}].{field} contains '{hit[0]}', a "
                            "batch delimiter the wire format cannot carry "
                            "there; nothing was sent",
                            "created": 0}
            fields = [f"scope={scope}", f"object_type={obj_type}"]
            if container:
                fields.append(f"container={container}")
            fields.append(f"properties={props}")
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid operations", "created": 0}

        wire = {"operations": "~~".join(op_strs)}
        return await _send_rule_aware(
            "obj_batch_create", [str(op.get("object_type", "")) for op in operations], wire,
            lambda: get_bridge().send_command_async("generic.batch_create", wire))

    @mcp.tool()
    async def obj_batch_delete(
        operations: list[dict[str, str]],
        confirm_delete_all: bool = False,
    ) -> dict[str, Any]:
        """Delete objects for many scope/type/filter sets (obj_delete items).

        What ``obj_delete(items=[...])`` runs, kept under this name for
        callers that use it. One round trip.

        Args:
            operations: List of delete dicts, each with:
                - scope: "active_doc" (default), "project", or
                  "doc:<absolute_path>".
                - object_type: Altium type name (e.g. "eJunction",
                  "eNoERC", "eWire", or a PCB type such as
                  "eTrackObject", which deletes from the active board
                  and takes only scope "active_doc").
                - filter: pipe-separated ``PropName=Value`` filter
                  conditions (AND logic), same format as
                  ``obj_delete``; a value may contain ';'
                  (Vertices=1,1;2,2). An EMPTY filter deletes every object
                  of that type in that scope.
            confirm_delete_all: required when any operation has an empty
                filter; otherwise nothing is sent.

        Returns:
            operations_processed, total, total_deleted and ``results``
            (per operation ``deleted`` and a ``note`` when it deleted
            nothing). An operation that stopped part way has a note
            starting ``partial:`` and its ``deleted`` counts what it
            removed; ``operations_partial`` counts them. One whose filter
            met sheet system parameters (never removed) names them in a
            note ``kept system parameters: ...``. Query before
            repeating a batch that failed or timed out.
        """
        op_strs: list[str] = []
        sweeping: list[str] = []
        for i, op in enumerate(operations):
            try:
                scope = scope_compact(op.get("scope", "active_doc"))
            except ScopeError as exc:
                return scope_refusal(exc, item=i, operations_processed=0)
            obj_type = op.get("object_type", "")
            filt = op.get("filter", "")
            # ';' separates fields within an op and '~~' separates ops,
            # so either inside a value reshapes the batch. The dangerous
            # shape: a '~~' inside filter fabricates a NEW op the
            # confirm_delete_all guard below never saw, and an
            # unfiltered delete rides in unconfirmed. Refuse rather than
            # strip: stripping can produce a different valid value.
            # filter goes last and is read to the end of its op, so it
            # may hold ';' (a signal harness's Vertices=x1,y1;x2,y2).
            for field, value, delims in (("scope", scope, (";", "~~")),
                                         ("object_type", obj_type, (";", "~~")),
                                         ("filter", filt, ("~~",))):
                if any(d in str(value) for d in delims):
                    return {"ok": False, "reason":
                            f"operations[{i}].{field} contains "
                            f"{' or '.join(repr(d) for d in delims)}, the "
                            "batch delimiter; the wire format cannot carry "
                            "it, so this batch is refused rather than reshaped",
                            "operations_processed": 0}
            if not obj_type:
                return {"ok": False, "reason": f"operations[{i}] needs "
                        "object_type; nothing was sent",
                        "operations_processed": 0}
            bad = filter_problem(filt)
            if bad:
                return bad_filter(bad, operations_processed=0)
            if not str(filt).strip():
                sweeping.append(f"{obj_type} in {scope}")
            op_strs.append(
                f"scope={scope};object_type={obj_type};filter={filt}"
            )

        if not op_strs:
            return {"error": "No valid operations", "operations_processed": 0}

        # obj_delete refuses an unfiltered delete and then tells the
        # caller to come here instead, so without this the guard is just
        # a detour. One op with a blank filter is enough: the others
        # would still run, and a partly-applied batch is harder to
        # reason about afterwards than one that did nothing.
        if sweeping and not confirm_delete_all:
            return {
                "error": (
                    "Safety guard: these operations have an empty filter "
                    f"and would delete ALL matching objects: {sweeping}. "
                    "Add a filter to select specific objects, or set "
                    "confirm_delete_all=True to sweep them."
                ),
                "operations_processed": 0,
                "unfiltered_operations": sweeping,
            }

        wire = {"operations": "~~".join(op_strs)}
        return await _send_rule_aware(
            "obj_batch_delete", [str(op.get("object_type", "")) for op in operations], wire,
            lambda: get_bridge().send_command_async("generic.batch_delete", wire))

    @mcp.tool()
    async def sch_place_wires(
        wires: list[dict[str, float]],
    ) -> dict[str, Any]:
        """Place MANY wire segments on the active schematic in ONE call.

        Not the way to wire a sheet: sch_draw_template draws a whole
        block from a template, with the pin ends worked out and the
        wiring checked. Use this for a few segments on an existing sheet.

        Args:
            wires: List of wire dicts, each with x1, y1, x2, y2 in mils.
                Fractions are kept, so a pin end on a metric grid
                (30905.45) is met exactly.

        Returns:
            Dict with placed, failed, total counts.
        """
        op_strs: list[str] = []
        for w in wires:
            op_strs.append(
                f"x1={format_length(w.get('x1', 0))};y1={format_length(w.get('y1', 0))};"
                f"x2={format_length(w.get('x2', 0))};y2={format_length(w.get('y2', 0))}"
            )
        if not op_strs:
            return {"error": "No wires provided", "placed": 0}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.place_wires",
            {"wires": "~~".join(op_strs)},
        )

    @mcp.tool()
    async def sch_place_components(
        placements: list[dict[str, Any]],
        document_path: Optional[str] = None,
        allow_manual_layout: bool = False,
        tidy: bool = True,
    ) -> dict[str, Any]:
        """Place MANY schematic components from libraries in ONE call.

        Not the way to draw a schematic: four or more parts onto a sheet
        with two or fewer is refused. sch_draw_template draws a whole
        block from a template. Use this to add parts to an existing sheet.
        Parts land on the ACTIVE sheet unless ``document_path`` is given;
        a sheet just created is not focused, so always pass it.

        Args:
            placements: [{lib_reference (required), x, y (mils),
                library_path (empty: an open library), designator,
                rotation (0/90/180/270), footprint, part_id}]. With
                ``footprint`` naming one of the symbol's PCB models (any
                case), that model becomes current; ``part_id`` picks which
                part of a multi-part symbol goes down.
            document_path: .SchDoc to focus and place onto.
            allow_manual_layout: True places your own coordinates onto an
                empty sheet anyway; say why.
            tidy: Make each placed part match the sheet: its library
                link (a loaded part says "*", and Altium then will not
                change its Design Item ID), the parameters its models
                bring hidden, and the sheet's designator font. Listed
                per part in ``tidied``.

        Returns:
            Dict with placed, failed, total counts, footprints_chosen, and
            placed_bboxes (per-part visual bbox, body_bbox, visible_labels);
            footprint_issues lists a part whose symbol has no model of
            that name (with the models it has) or whose choice did not
            take. Such a part is placed on its library's model.
            ``libraries_unsaved`` lists a library that had unsaved edits:
            on AD 23.3 its parts are placed as last SAVED, without pins or
            graphics added since. Save it and place again.
        """
        refusal = _unknown_keys_refusal(
            placements, PLACEMENT_KEYS,
            "place parts from a library path that never arrived")
        if refusal is not None:
            return refusal

        op_strs: list[str] = []
        for p in placements:
            lib_ref = str(p.get("lib_reference", "")).strip()
            if not lib_ref:
                continue
            fields = [
                f"library_path={payload_safe(p.get('library_path', ''))}",
                f"lib_reference={payload_safe(lib_ref)}",
                f"x={_mils(p.get('x', 0))}",
                f"y={_mils(p.get('y', 0))}",
                f"rotation={int(p.get('rotation', 0))}",
            ]
            if p.get("designator"):
                fields.append(f"designator={p['designator']}")
            if p.get("footprint"):
                fields.append(f"footprint={payload_safe(p['footprint'])}")
            part_no = p.get("part_id")
            if part_no is not None:
                fields.append("part_id=" + str(int(part_no)))
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid placements", "placed": 0}

        bridge = get_bridge()
        refusal = await _refuse_manual_sheet_layout(
            bridge, len(op_strs), document_path, allow_manual_layout)
        if refusal is None:
            refusal = await _focus_sheet(bridge, document_path)
        if refusal is not None:
            return refusal
        batch = {"placements": "~~".join(op_strs), "tidy": str(bool(tidy)).lower()}
        return await bridge.send_command_async(
            "generic.place_sch_components_from_library", batch)

    @mcp.tool()
    async def sch_place_vault_components(
        placements: list[dict[str, Any]],
        vault: str = "",
        document_path: Optional[str] = None,
        lib_identifier_kind: Optional[int] = None,
        allow_manual_layout: bool = False,
    ) -> dict[str, Any]:
        """Place MANY managed (Workspace) components in ONE call.

        ``sch_place_components`` for Workspace parts, placed by Design
        Item ID and kept linked. The same hand-drawing rule applies (four
        or more parts onto a near-empty sheet is refused). Part numbers
        are not looked up; ``lib_get_vault_component`` checks an ID.

        Args:
            placements: dicts with "design_item_id" (required), ``x``,
                ``y`` (mils), optional ``designator``, ``rotation`` and
                ``part_id`` (which part of a multi-part component goes
                down; default 1, set before the part reaches the sheet).
            vault: The Workspace name; usually read off managed parts on
                an open sheet. If refused, ask the user, don't invent it.
            document_path: The .SchDoc to focus and place onto.
            lib_identifier_kind: Load kind, default 4 (VaultName).
            allow_manual_layout: Place onto a near-empty sheet anyway.

        Returns:
            ``placed``, ``linked`` (read back a VaultGUID and ItemGUID),
            ``failed``, ``total``, ``vault``, lib_identifier_kind,
            ``loader_callable``, ``note``, ``items`` (``part_id`` as read
            back; ``reason`` PLACED_WITHOUT_LINK, PART_REFUSED (on the
            sheet as another part), NOT_FOUND_IN_VAULT or LOAD_RAISED).
        """
        refusal = _unknown_keys_refusal(
            placements, MANAGED_PLACEMENT_KEYS,
            "place parts without what those keys were meant to say")
        if refusal is not None:
            return refusal
        op_strs: list[str] = []
        for p in placements:
            item_id = str(p.get("design_item_id", "")).strip()
            if not item_id:
                continue
            fields = [
                f"design_item_id={payload_safe(item_id)}",
                f"x={_mils(p.get('x', 0))}",
                f"y={_mils(p.get('y', 0))}",
                f"rotation={int(p.get('rotation', 0))}",
            ]
            if p.get("designator"):
                fields.append(f"designator={payload_safe(p['designator'])}")
            if p.get("part_id") not in (None, ""):
                try:
                    fields.append(f"part_id={int(p['part_id'])}")
                except (TypeError, ValueError):
                    return {"error": "BAD_PART_ID", "reason":
                            f"part_id {p['part_id']!r} is not a whole number; "
                            "nothing was placed", "placed": 0}
            op_strs.append(";".join(fields))
        if not op_strs:
            return {"error": "No valid placements", "placed": 0}

        bridge = get_bridge()
        refusal = await _refuse_manual_sheet_layout(
            bridge, len(op_strs), document_path, allow_manual_layout)
        if refusal is None:
            refusal = await _focus_sheet(bridge, document_path)
        if refusal is not None:
            return refusal
        params: dict[str, Any] = {"placements": "~~".join(op_strs)}
        if vault:
            params["vault"] = vault
        if lib_identifier_kind is not None:
            params["lib_identifier_kind"] = int(lib_identifier_kind)
        return await bridge.send_command_async(
            "generic.place_sch_vault_components", params)

    @mcp.tool()
    async def sim_attach_primitives(
        attachments: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Attach SPICE primitives to MANY components in ONE call.

        For the ``needs_primitive`` list from `sim_get_readiness`, all in
        one call.

        Args:
            attachments: List of attach dicts, each with:
                - designator (str, required)
                - primitive  (str, required), R/L/C/V/I/D/Q/M/X
                - value      (str, optional), "10k", "100n",
                  "DC 5", "SIN(0 1 1k)", etc.
                - spice_model (str, optional), model name for
                  semi/sub-circuit parts
                - sim_kind   (str, optional), "General" /
                  "Subcircuit" / "Model"

        Returns:
            Dict with attached, failed, total counts.
        """
        op_strs: list[str] = []
        for a in attachments:
            desig = str(a.get("designator", "")).strip()
            prim = str(a.get("primitive", "")).strip().upper()
            if not desig or not prim:
                continue
            fields = [f"designator={desig}", f"primitive={prim}"]
            if a.get("value"):
                fields.append(f"value={a['value']}")
            if a.get("spice_model"):
                fields.append(f"spice_model={a['spice_model']}")
            if a.get("sim_kind"):
                fields.append(f"sim_kind={a['sim_kind']}")
            op_strs.append(";".join(fields))

        if not op_strs:
            return {"error": "No valid attachments", "attached": 0}

        bridge = get_bridge()
        return await bridge.send_command_async(
            "generic.attach_spice_primitives",
            {"attachments": "~~".join(op_strs)},
        )

    # Schematic power ports, net labels, and free text are placed via the
    # dedicated handlers place_power_port / place_net_label / place_note.


#: Power port styles the bridge draws (Utils.pas IsPowerPortStyle).
POWER_PORT_STYLES = ("circle", "arrow", "bar", "wave",
                     "gnd_power", "gnd_signal", "gnd_earth")

#: Sheet sizes generic.set_sheet_size can set (the OrCAD set it cannot).
_SHEET_STYLES_SETTABLE = frozenset({
    "A4", "A3", "A2", "A1", "A0", "A", "B", "C", "D", "E",
    "LETTER", "LEGAL", "TABLOID"})


def _outside_sheet_report(frame: dict, Box, fit_report, limit: int) -> dict:
    """Outside-the-sheet verdict from a generic.get_sheet_frame reply.

    The title block is the template's graphics in the bottom-right quarter of
    the frame; without a template, Altium's standard block is assumed when
    the title block is on."""
    fx, fy = float(frame["frame_x"]), float(frame["frame_y"])
    boxes = []
    for o in frame.get("objects") or []:
        x1, y1, x2, y2 = o["bbox"]
        kind = str(o.get("type", ""))
        if kind == "parameter":     # a document field, never drawn at 0,0
            continue
        boxes.append(Box(kind, o.get("label", ""), min(x1, x2), min(y1, y2),
                         max(x1, x2), max(y1, y2)))
    title = None
    corner = [b for b in frame.get("template_boxes") or []
              if min(b[0], b[2]) > fx / 2 and max(b[1], b[3]) < fy / 2]
    if corner:
        tx1 = min(min(b[0], b[2]) for b in corner)
        ty2 = max(max(b[1], b[3]) for b in corner)
        title = (fx - tx1, ty2)
    elif frame.get("title_block_on", True):
        from eda_agent.design.sheet_fit import DEFAULT_TITLE_BLOCK
        title = DEFAULT_TITLE_BLOCK
    style_names = ["A4", "A3", "A2", "A1", "A0", "A", "B", "C", "D", "E",
                   "LETTER", "LEGAL", "TABLOID", "ORCADA", "ORCADB", "ORCADC",
                   "ORCADD", "ORCADE"]
    style = int(frame.get("sheet_style", 0) or 0)
    size = "CUSTOM" if frame.get("use_custom") else (
        style_names[style] if 0 <= style < len(style_names) else "CUSTOM")
    report = fit_report(boxes, size, frame=(fx, fy), title_block=title)
    report["outside"] = report["outside"][:limit]
    if report.get("verdict") == "enlarge" and frame.get("template"):
        from eda_agent.design.sheet_fit import template_for_size
        report["to_template"] = template_for_size(frame["template"],
                                                  report["to_size"])
        if not report["to_template"]:
            report["template_note"] = (
                f"no {report['to_size']} template of the same family was "
                f"found beside {frame['template']}")
    return {"ok": True, "file_path": frame.get("file_path", ""),
            "template": frame.get("template", ""), "objects": len(boxes),
            "title_block": list(title) if title else None,
            "truncated": bool(frame.get("truncated")), **report}
