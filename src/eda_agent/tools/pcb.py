# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""PCB-specific tools for Altium Designer MCP Server.

Provides high-level PCB operations: net classes, design rules, DRC,
component placement, trace lengths, layer stackup, board outline, etc.
"""

import difflib
import json
import math
import re
from typing import Any, Optional, Union

from pydantic import ValidationError

from ..bridge import get_bridge
from ..bridge.exceptions import AltiumCommandError
from ..layout.partial import read_geometry
from ..layout.stack_model import (
    drill_pair_stacks,
    impedance_by_stack,
    impedance_mode_edits,
    impedance_solve_report,
    read_stack_model,
)
from ..design import fab_library
from ..export.csv_text import original_text
from ..placement import (
    BoardRegion,
    PlaceComp,
    PlaceNet,
    PlaceOptions,
    PlacePin,
    hpwl,
    overlap_pair_count,
    plan_placement,
    rotate_offset,
)
from .bulk_hints import BulkHintTracker
from .datasheet_hints import tag_response
from .editor_options import run_options
from .list_keys import unread_keys
from ..layout import pad_relief
from ..layout import dimensions
from .library import _angle_text, _custom_pads_payload, _edge_arc, _mils
from ..bridge.payload import payload_safe
from ..units import MILS_PER_MM, format_length, length_in, normalise_units

#: What pcb_place_components passes on for a part's designator ("name_")
#: and comment ("comment_") text.
_LABEL_FIELDS = ("shown", "layer", "height", "stroke", "angle", "mirror", "x", "y")

#: What each list of a tool is read for; another key refuses the call.
_MOVE_KEYS = frozenset({"designator", "x", "y", "rotation"})
#: footprint and comment come with pcb_export_coordinates and change nothing.
_IMPORT_KEYS = _MOVE_KEYS | {"side", "layer", "footprint", "comment"}
_PLACED_PAD_KEYS = frozenset({"x", "y", "rotation", "name", "layer", "net"})
_PART_KEYS = frozenset({
    "footprint", "library_path", "lib_reference", "designator", "comment",
    "layer", "unique_id", "x", "y", "rotation", "pad_nets",
    *(f"{text}_{part}" for text in ("name", "comment") for part in _LABEL_FIELDS)})

#: The dump and the apply pass of pcb_apply_geometry_map each walk every
#: free primitive of a board, tens of thousands on a large one.
_GEOMETRY_MAP_TIMEOUT = 1800.0


def _list_field(value: Any, what: str) -> str:
    """A name inside a comma / pipe separated list row: one holding either
    separator would shift every field after it, so it is refused."""
    text = str(value or "")
    if "," in text or "|" in text:
        raise ValueError(f"{what} {text!r} holds ',' or '|', which separate "
                         f"the list's fields and rows")
    return text


def items_from_file(inline: Optional[list], file: str, key: str
                    ) -> tuple[Optional[list], Optional[dict[str, Any]]]:
    """The list a place tool works on: given inline or read from a JSON
    file, so hundreds of objects need not ride in the call.

    The file holds the list itself or an object with it under ``key``.
    Returns ``(items, None)``, or ``(None, refusal)`` when both, neither
    or an unreadable file was given.
    """
    if file and inline:
        return None, {"success": False,
                      "error": f"give {key} or file, not both"}
    if not file:
        if inline is None:
            return None, {"success": False, "error": f"give {key} or file"}
        return list(inline), None
    from pathlib import Path
    try:
        data = json.loads(Path(file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, {"success": False, "error": f"could not read {file}: {e}"}
    if isinstance(data, dict):
        data = data.get(key)
    if not isinstance(data, list) or not all(isinstance(d, dict) for d in data):
        return None, {"success": False,
                      "error": f"{file} must hold a list of {key}, or an "
                               f"object with that list under {key!r}"}
    return data, None


def _map_summary(reply: Any) -> Any:
    """A geometry-map reply cut down to its counts: per kind with entries,
    what matched and what did not (with a few samples when something did
    not), and the apply pass without its per-kind table."""
    if not isinstance(reply, dict) or "match" not in reply:
        return reply
    out = {k: reply[k] for k in ("board", "dry_run", "success", "error", "out_of_range")
           if k in reply}
    match = {}
    for kind, rep in reply["match"].items():
        if not isinstance(rep, dict) or not rep.get("entries"):
            continue
        row = {k: rep.get(k, 0) for k in ("entries", "matched", "unmatched",
                                          "ambiguous", "refused")}
        if rep.get("samples") and row["matched"] != row["entries"]:
            row["samples"] = rep["samples"][:5]
        match[kind] = row
    out["match"] = match
    if isinstance(reply.get("apply"), dict):
        out["apply"] = {k: v for k, v in reply["apply"].items() if k != "by_kind"}
    return out


#: What ``side`` of a placement may say, without "layer" or "side" after it.
_PLACEMENT_SIDES = {"top": "TopLayer", "t": "TopLayer", "bottom": "BottomLayer",
                    "bot": "BottomLayer", "b": "BottomLayer"}

#: pcb_physical_stack's dielectric_type numbers as the Layer Stack Manager
#: names them.
_DIELECTRIC_KIND = {1: "core", 2: "prepreg", 3: "solder_mask"}


def stack_manager_out_of_step(manager: dict[str, Any],
                              physical: dict[str, Any]) -> list[dict[str, Any]]:
    """Where the Layer Stack Manager's own model disagrees with the board.

    ``manager`` is a pcb.layer_stack_manager reply, ``physical`` a
    pcb.physical_stack reply. The manager keeps its own copy of the stack
    and a script write to the board's stack does not reach it, so the
    manager can go on showing old values. Each difference is one entry
    (layer, field, board, stack_manager); none means the two agree.
    Paste layers are the board's only (the manager has none).
    """
    out: list[dict[str, Any]] = []
    lsm = {l.get("name"): l for l in manager.get("layers") or []}
    board = {l.get("name"): l for l in physical.get("layers") or []
             if l.get("kind") != "paste"}
    for name, b in board.items():
        m = lsm.get(name)
        if m is None:
            out.append({"layer": name, "field": "layer",
                        "board": b.get("kind"), "stack_manager": None})
            continue
        # The manager gives an overlay no thickness (the board 0.25 mil):
        # only layers with a real thickness are compared.
        bt, mt = b.get("thickness_mils"), m.get("thickness_mils")
        if (b.get("kind") in ("copper", "dielectric", "solder_mask")
                and isinstance(bt, (int, float)) and isinstance(mt, (int, float))
                and abs(bt - mt) > 0.01):
            out.append({"layer": name, "field": "thickness_mils",
                        "board": bt, "stack_manager": mt})
        if b.get("kind") in ("dielectric", "solder_mask"):
            try:
                mdk = float(m.get("dielectric_constant") or "nan")
            except ValueError:
                mdk = math.nan
            bdk = b.get("constant")
            if isinstance(bdk, (int, float)) and not abs(bdk - mdk) <= 1e-6:
                out.append({"layer": name, "field": "dielectric_constant",
                            "board": bdk, "stack_manager": m.get("dielectric_constant")})
            if (b.get("material") or "") != (m.get("material") or ""):
                out.append({"layer": name, "field": "material",
                            "board": b.get("material"), "stack_manager": m.get("material")})
            kind = _DIELECTRIC_KIND.get(b.get("dielectric_type"))
            if kind in ("core", "prepreg") and m.get("type") in ("core", "prepreg") and kind != m.get("type"):
                out.append({"layer": name, "field": "type",
                            "board": kind, "stack_manager": m.get("type")})
    for name, m in lsm.items():
        if name not in board:
            out.append({"layer": name, "field": "layer",
                        "board": None, "stack_manager": m.get("type")})
    return out


async def _stack_model(bridge: Any) -> tuple[Optional[dict[str, Any]], str]:
    """Every layer stack of the board, from the Layer Stack Manager's model.

    Returns the parsed model (layout.stack_model.read_stack_model) and the
    raw XML, or None and why it could not be read (the manager is not
    readable below AD 22, or the reply carried no model).
    """
    try:
        reply = await bridge.send_command_async("pcb.layer_stack_manager",
                                                {"include_model": "xml"})
    except AltiumCommandError as exc:  # refused below AD 22
        return None, str(exc)
    xml = reply.get("model") if isinstance(reply, dict) else None
    if not xml:
        why = reply.get("error") or reply.get("message") if isinstance(reply, dict) else ""
        return None, str(why or "the Layer Stack Manager returned no model")
    try:
        return read_stack_model(xml), xml
    except (ValueError, SyntaxError) as exc:  # ET.ParseError is a SyntaxError
        return None, "the Layer Stack Manager's model did not parse: %s" % exc


#: The Layer Stack Manager's type ids for a core and a prepreg, and the
#: DIELTYPE number its records give each (pcb_physical_stack's numbers).
_LSM_DIELECTRIC_TYPE = {"core": ("{136C62EF-1FA6-4897-AE71-7E797B632B92}", "1"),
                        "prepreg": ("{1A79611A-039D-4D40-A204-53C26C50F8B5}", "2")}


async def sync_stack_manager(bridge: Any, dry_run: bool = False) -> dict[str, Any]:
    """Write the board's stack values into the Layer Stack Manager's own copy.

    Shared by pcb_sync_stack_manager and the tools that change the board's
    stack, which run it after a change: a board without the manager's copy,
    or one already in step, reads in step and nothing is loaded. Where the
    script refuses the manager (below AD 22) the sync is skipped and says
    so: the board's own stack was written, and that write stands.
    """
    try:
        lsm = await bridge.send_command_async(
            "pcb.layer_stack_manager", {"include_model": "records"})
    except AltiumCommandError as exc:
        if getattr(exc, "code", "") != "UNSUPPORTED_VERSION":
            raise
        return {"skipped": True, "in_step": None, "reason": str(exc)}
    if not isinstance(lsm, dict) or "layers" not in lsm:
        return lsm
    physical = await bridge.send_command_async("pcb.physical_stack", {})
    diff = stack_manager_out_of_step(lsm, physical)
    if not diff:
        return {"in_step": True, "changes": [], "dry_run": dry_run}
    differ = [d for d in diff if d.get("field") == "layer"]
    if differ:
        return {"ok": False, "in_step": False, "layers_differ": differ,
                "reason": ("the board and the Layer Stack Manager do not have "
                           "the same layers; add or remove them in the Layer "
                           "Stack Manager")}
    kinds = {l.get("name"): l.get("kind") for l in physical.get("layers") or []}
    model, changes = stack_model_edits(lsm.get("model") or "", diff, kinds)
    if dry_run or not changes:
        return {"in_step": False, "changes": changes, "dry_run": dry_run}
    applied = await bridge.send_command_async(
        "pcb.load_stack_manager_model", {"model": model})
    if not isinstance(applied, dict) or applied.get("success") is False:
        return applied
    after = await bridge.send_command_async("pcb.layer_stack_manager", {})
    physical_after = await bridge.send_command_async("pcb.physical_stack", {})
    left = (stack_manager_out_of_step(after, physical_after)
            if isinstance(after, dict) and "layers" in after else None)
    # The apply writes the model into the board: the board's own stack
    # must read as it did before, or the resync changed the design.
    changed = board_stack_changes(physical, physical_after)
    return {"in_step": False, "changes": changes, "dry_run": False,
            "in_step_after": left == [] and not changed,
            "out_of_step_after": left, "board_changed": changed,
            "symmetric": applied.get("symmetric"),
            "symmetric_after": applied.get("symmetric_after"),
            "rules_relinked": applied.get("rules_relinked"),
            "profile_rules": applied.get("profile_rules")}


def board_stack_changes(before: dict[str, Any],
                        after: dict[str, Any]) -> list[dict[str, Any]]:
    """Each layer value of the board's stack that differs between two
    pcb.physical_stack replies (layer, field, before, after)."""
    fields = ("kind", "thickness_mils", "constant", "material", "dielectric_type")
    old = {l.get("name"): l for l in before.get("layers") or []}
    new = {l.get("name"): l for l in after.get("layers") or []}
    out: list[dict[str, Any]] = []
    for name in list(old) + [n for n in new if n not in old]:
        a, b = old.get(name), new.get(name)
        if a is None or b is None:
            out.append({"layer": name, "field": "layer",
                        "before": a and a.get("kind"), "after": b and b.get("kind")})
            continue
        for field in fields:
            x, y = a.get(field), b.get(field)
            if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                if abs(x - y) <= 1e-6:
                    continue
            elif x == y:
                continue
            out.append({"layer": name, "field": field, "before": x, "after": y})
    return out


#: The Layer Stack Manager's copper weight to thickness: 1 oz reads 1.4 mil.
_MILS_PER_OZ = 1.4


def _record_number(value: Any) -> str:
    return f"{float(value):g}"


def stack_model_edits(model: str, out_of_step: list[dict[str, Any]],
                      kinds: dict[str, str]) -> tuple[str, list[dict[str, Any]]]:
    """Write the board's values into the Layer Stack Manager's model.

    ``model`` is the manager's model as |KEY=VALUE| records (its format 0),
    ``out_of_step`` what stack_manager_out_of_step found and ``kinds`` each
    layer's kind on the board (copper, dielectric, solder_mask). Each value
    is written to both records the manager keeps for it: the stack record
    (COPTHICK, DIELHEIGHT, DIELCONST, DIELMATERIAL, DIELTYPE) and its own
    ($LSM$...). A layer only one side has is not edited here. Returns the
    model and one change per value written (layer, field, value).
    """
    body = model.lstrip("\ufeff")
    recs = body.split("|")
    index: dict[str, str] = {}
    for rec in recs:
        key, _, value = rec.partition("=")
        if key.startswith("LAYER_V8_") and key.endswith("NAME") and "_{" not in key:
            index.setdefault(value, key[len("LAYER_V8_"):-len("NAME")])

    def put(n: str, key: str, value: str) -> None:
        full = f"LAYER_V8_{n}{key}"
        for i, rec in enumerate(recs):
            if rec.partition("=")[0] == full:
                recs[i] = f"{full}={value}"
                return
        # Not there yet: before the layer's per-stack records.
        at = next((i for i, rec in enumerate(recs)
                   if rec.startswith(f"LAYER_V8_{n}_{{")), len(recs))
        recs.insert(at, f"{full}={value}")

    changes: list[dict[str, Any]] = []
    for diff in out_of_step:
        name, field, value = diff.get("layer"), diff.get("field"), diff.get("board")
        n = index.get(name)
        if n is None or field == "layer" or value is None:
            continue
        if field == "thickness_mils":
            copper = kinds.get(name) == "copper"
            text = _record_number(value) + "mil"
            put(n, "COPTHICK" if copper else "DIELHEIGHT", text)
            put(n, "$LSM$Thickness", text)
            if copper:
                # The manager derives a copper layer's thickness from its
                # weight on load: a stale weight puts the old thickness back.
                put(n, "$LSM$Weight", _record_number(float(value) / _MILS_PER_OZ) + "oz")
        elif field == "dielectric_constant":
            text = _record_number(value)
            put(n, "DIELCONST", text)
            put(n, "$LSM$DielectricConstant", text)
        elif field == "material":
            text = str(value)
            put(n, "DIELMATERIAL", text)
            put(n, "$LSM$Material", text)
        elif field == "type" and value in _LSM_DIELECTRIC_TYPE:
            type_id, number = _LSM_DIELECTRIC_TYPE[value]
            text = str(value)
            put(n, "TYPEID", type_id)
            put(n, "DIELTYPE", number)
        else:
            continue
        changes.append({"layer": name, "field": field, "value": text})
    if changes:
        # Loaded as symmetric, the manager mirrors one half of the stack
        # onto the other, over the values just written. It is loaded
        # non-symmetric; the load asks for symmetry back afterwards and
        # Altium keeps it only when the stack is.
        for i, rec in enumerate(recs):
            key, _, value = rec.partition("=")
            if (key.startswith("LAYERSUBSTACK_V8_") and key.endswith("SYMMETRIC")
                    and value == "True"):
                recs[i] = f"{key}=False"
    return "|".join(recs), changes


def _build_objective_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
    region_obj,
    grid_mils: float,
    clearance_mils: float,
) -> dict[str, Any]:
    """Score a proposed placement on the full multi-term objective.

    Pure Python; reuses the scorer in ``design.pcb_placement`` so both
    auto-placement cores report the same un-weighted term breakdown
    (wirelength, layer-change proxy, congestion, overlap, board-edge,
    decoupling proximity, connector banding, thermal) plus the weighted
    total, a legality flag, and the achieved utilization. Components all
    sit on the top side here, so the via term is structurally zero.
    """
    from ..design import pcb_placement as _construct

    rules = _construct.DesignRules(
        grid=float(grid_mils),
        component_clr=float(clearance_mils),
    )
    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    report = _construct.score(
        place_comps, pos, rot, sides, place_nets, region_obj,
        rules, _construct.ObjectiveWeights(),
    )
    out = report.as_dict()
    out["weighted_total"] = round(report.weighted_total, 3)
    out["legal"] = bool(report.legal)
    out["utilization"] = round(report.utilization, 4)
    for key in list(out):
        if isinstance(out[key], float):
            out[key] = round(out[key], 3)
    return out


def _build_net_length_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
    critical: set,
    top: int = 8,
) -> dict[str, Any]:
    """Per-net physical bounding span (mils) of the proposed placement.

    Reuses ``design.pcb_placement.net_spans`` so the diagnostic matches the
    same pin geometry the scorer sees. Returns the ``top`` longest nets
    (the routing risk / candidates to mark critical) plus the achieved span
    of every net the caller already flagged critical.
    """
    from ..design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    spans = _construct.net_spans(place_comps, pos, rot, sides, place_nets)
    ordered = sorted(spans.items(), key=lambda kv: (-kv[1], kv[0]))
    report: dict[str, Any] = {
        "longest_nets": [
            {"net": n, "span_mils": round(v, 1)} for n, v in ordered[:top]
        ],
    }
    if critical:
        report["critical_net_spans"] = {
            n: round(spans[n], 1) for n, _ in ordered if n.upper() in critical
        }
    return report


def _build_decoupling_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
) -> list:
    """Structural decoupling analysis of the proposed placement.

    Reuses ``design.pcb_placement.decoupling_report`` to surface which cap
    decouples which IC (found on the connectivity graph, never by name) and
    the achieved centre-to-power-pin distance in mils, worst first -- so the
    caller can confirm decaps landed tight against their ICs.
    """
    from ..design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    return _construct.decoupling_report(place_comps, pos, rot, sides, place_nets)


# A net touching more than this many parts is treated as a power/ground rail
# (routed as a plane/pour) and excluded from the SIGNAL ratsnest count, since
# its crossings do not become signal vias.
_RATSNEST_SIGNAL_FANOUT = 4


def _build_ratsnest_report(
    place_comps: list,
    positions: dict[str, tuple],
    rotations: dict[str, float],
    place_nets: list,
) -> dict[str, Any]:
    """Ratsnest crossing counts as a routability / via-pressure indicator.

    ``signal_crossings`` excludes high-fanout rails (planes carry no signal
    via) and is the figure that predicts routing difficulty; ``total_crossings``
    is the conservative all-net count (power assumed routed as traces).
    """
    from ..design import pcb_placement as _construct

    pos = {r: [float(c[0]), float(c[1])] for r, c in positions.items()}
    rot = {c.ref: float(rotations.get(c.ref, c.rotation)) for c in place_comps}
    sides = {c.ref: 1 for c in place_comps}
    return {
        "signal_crossings": _construct.ratsnest_crossings(
            place_comps, pos, rot, sides, place_nets,
            max_fanout=_RATSNEST_SIGNAL_FANOUT),
        "total_crossings": _construct.ratsnest_crossings(
            place_comps, pos, rot, sides, place_nets),
        "signal_fanout_cap": _RATSNEST_SIGNAL_FANOUT,
    }


def _build_placement_summary(
    objective_report: dict[str, Any],
    ratsnest: dict[str, Any],
    decoupling: list,
    suggested_board: Optional[dict[str, Any]],
) -> str:
    """One-line, human/LLM-readable assessment of the placement, synthesising
    the detailed reports so a caller can judge quality at a glance."""
    parts: list[str] = []
    parts.append("legal" if objective_report.get("legal")
                 else "ILLEGAL (courtyard overlap)")
    util = objective_report.get("utilization")
    if util is not None:
        parts.append(f"{round(float(util) * 100)}% board utilization")
    sx = ratsnest.get("signal_crossings")
    if sx is not None:
        tag = "routable" if sx <= 2 else "review routability"
        parts.append(f"{sx} signal-net ratsnest crossing(s) ({tag})")
    if decoupling:
        worst = max(d["distance_mils"] for d in decoupling)
        parts.append(f"{len(decoupling)} decap(s) detected, worst "
                     f"{worst:.0f} mils from its IC power pin")
    if suggested_board:
        parts.append(f"suggested board {suggested_board['width']:.0f}x"
                     f"{suggested_board['height']:.0f} mils")
    return "; ".join(parts) + "."


NETLIST_CSV_HEADER = ("component", "pin", "pin_name", "net")

# The fitted-classes pcb_filter_variant_components can select. Validated
# in Python because the Pascal cannot: PCB_FilterVariantComponents tests
# 'all_fitted', 'fitted_original' and 'alternate' in an If chain whose
# implicit else is not_fitted, so an unrecognised word silently selects
# the not-fitted parts. It then echoes the caller's own string back as
# "select", so the reply CONFIRMS the class that was not selected.
#
# A typo of "alternate" therefore selects the opposite class and says it
# did what was asked. Anything acting on that selection, a delete, a
# component class, a variant review, acts on the wrong components.
FILTER_VARIANT_SELECT = (
    "not_fitted", "fitted_original", "alternate", "all_fitted")


def parse_tabular_netlist(text: str) -> dict[str, Any]:
    """Parse the tabular netlist CSV that ``proj_export_netlist`` writes.

    One ``component,pin,pin_name,net`` row per pin-net node, header row
    first. Pure Python (no Altium round-trip), so the SCH->PCB bridge
    derivation is unit-testable offline.

    Returns ``{"ok": True, "nodes": [(component, pin, pin_name, net), ...],
    "skipped_rows": N}`` -- nodes in file order, rows with a missing
    component/pin/net or a wrong field count counted in ``skipped_rows`` --
    or ``{"ok": False, "reason": ...}`` when the text is empty or the
    header is not the tabular-netlist header.
    """
    import csv
    import io

    rows = [r for r in csv.reader(io.StringIO(text)) if r]
    if not rows:
        return {"ok": False, "reason": "empty netlist text"}
    header = tuple(c.strip().lower() for c in rows[0])
    if header != NETLIST_CSV_HEADER:
        return {
            "ok": False,
            "reason": (
                "not a tabular netlist (expected header "
                f"'{','.join(NETLIST_CSV_HEADER)}', got "
                f"'{','.join(rows[0])}'); export with "
                "proj_export_netlist(net_format='tabular')"
            ),
        }
    nodes: list[tuple[str, str, str, str]] = []
    skipped = 0
    for row in rows[1:]:
        if len(row) != 4:
            skipped += 1
            continue
        comp, pin, pin_name, net = (original_text(c.strip()) for c in row)
        if not comp or not pin or not net:
            skipped += 1
            continue
        nodes.append((comp, pin, pin_name, net))
    return {"ok": True, "nodes": nodes, "skipped_rows": skipped}


def derive_netlist_build(
    nodes: list[tuple[str, str, str, str]],
) -> dict[str, Any]:
    """Derive the net-creation and pad-binding work lists from netlist nodes.

    Input: ``(component, pin, pin_name, net)`` tuples (the shape
    ``parse_tabular_netlist`` returns). Output dict:

    - ``nets``: distinct net names, sorted (deterministic input for
      ``pcb_create_nets_from_list``).
    - ``bindings``: one ``{"designator", "pin", "net"}`` dict per node,
      grouped by designator (the Pascal handler caches the component
      lookup per consecutive designator run). Duplicate
      (designator, pin) rows collapse to the first occurrence.
    - ``components``: distinct designators, sorted.
    """
    nets: set[str] = set()
    components: set[str] = set()
    seen_pads: set[tuple[str, str]] = set()
    by_comp: dict[str, list[dict[str, str]]] = {}
    for comp, pin, _pin_name, net in nodes:
        nets.add(net)
        components.add(comp)
        if (comp, pin) in seen_pads:
            continue
        seen_pads.add((comp, pin))
        by_comp.setdefault(comp, []).append(
            {"designator": comp, "pin": pin, "net": net}
        )
    bindings = [b for comp in sorted(by_comp) for b in by_comp[comp]]
    return {
        "nets": sorted(nets),
        "bindings": bindings,
        "components": sorted(components),
    }


def _encode_bindings_param(bindings: list[dict[str, Any]]) -> str:
    """Encode binding dicts into the ``~~``-op / ``;``-field wire grammar
    the Pascal ``NextBatchOp``/``GetBatchField`` helpers parse. Entries
    missing designator/pin/net are dropped (the caller reports counts)."""
    ops: list[str] = []
    for b in bindings:
        desig = str(b.get("designator", "")).strip()
        pin = str(b.get("pin", "")).strip()
        net = str(b.get("net", "")).strip()
        if not desig or not pin or not net:
            continue
        ops.append(f"designator={desig};pin={pin};net={net}")
    return "~~".join(ops)


#: The signature defaults of pcb_calc_termination's unit-suffixed
#: arguments, kept here so the alias handling can tell "the caller did
#: not pass this" from "the caller passed exactly the default". Without
#: that distinction a conflicting alias cannot be detected at all, and
#: the choice is between silently preferring one value and refusing
#: every call that supplies a terse spelling.
_TERMINATION_DEFAULTS = {
    "z0_ohms": 50.0,
    "dielectric_constant": 4.2,
    "driver_impedance_ohms": 0.0,
    "dielectric_height_mils": 0.0,
}


# ---------------------------------------------------------------------------
# Rule scope queries.
#
# A scope reaches Altium as Scope1Expression / Scope2Expression, assigned
# as a property: it is never written into script text, so there is nothing
# to escape. Altium's own query engine compiles it. Its precedence puts
# And, Or, Xor and Not ABOVE the comparisons (Query Language Reference
# TR0110, "Brackets and Order of Precedence"), so "IsPad AND HoleSize > 3"
# reads as "(IsPad AND HoleSize) > 3". Reported: that scope raised
# "; expected at Line:2, Char:76. Continue execution?" on every call, the
# rule was created anyway, and the Rules editor later said some rules had
# incorrect definitions. && and || bind after the comparisons.
# ---------------------------------------------------------------------------

_SCOPE_TOKEN = re.compile(
    r"'(?:''|[^'])*'|&&|\|\||<>|<=|>=|[=<>()]|[A-Za-z_][A-Za-z0-9_.]*|\S")
_SCOPE_LOGIC = {"and", "or", "xor", "not"}
_SCOPE_COMPARE = {"=", "<>", "<", ">", "<=", ">=", "like"}


def _scope_wraps(expr: str) -> list[tuple[int, int]]:
    """Spans of comparisons sharing a bracket level with And/Or/Xor/Not.

    Each span is one operand of the logical operator at that level, as
    ``(start, end)`` offsets into ``expr``. The And of ``Between a And b``
    is read as a logical And too, which changes nothing: neither side of
    it holds a comparison.
    """
    def level():
        return {"logic": False, "segments": [],
                "current": {"compare": False, "start": None, "end": None}}

    def extend(lev, start, end):
        seg = lev["current"]
        if seg["start"] is None:
            seg["start"] = start
        seg["end"] = end

    wraps: list[tuple[int, int]] = []

    def close(lev):
        segments = lev["segments"] + [lev["current"]]
        if lev["logic"] and any(s["compare"] for s in segments):
            wraps.extend((s["start"], s["end"]) for s in segments
                         if s["compare"] and s["start"] is not None)

    stack = [level()]
    for m in _SCOPE_TOKEN.finditer(expr):
        tok, start, end = m.group(0), m.start(), m.end()
        low = tok.lower()
        lev = stack[-1]
        if tok == "(":
            extend(lev, start, end)
            stack.append(level())
        elif tok == ")":
            if len(stack) > 1:
                close(stack.pop())
            extend(stack[-1], start, end)
        elif low in _SCOPE_LOGIC:
            lev["logic"] = True
            lev["segments"].append(lev["current"])
            lev["current"] = {"compare": False, "start": None, "end": None}
        else:
            if low in _SCOPE_COMPARE:
                lev["current"]["compare"] = True
            extend(lev, start, end)
    while stack:
        close(stack.pop())
    return wraps


def scope_problem(expr: str) -> tuple[str, str]:
    """``(reason, bracketed form)`` when Altium would misread a scope, else ('', '')."""
    text = str(expr or "")
    wraps = _scope_wraps(text)
    if not wraps:
        return "", ""
    inserts = sorted([(s, "(") for s, _ in wraps] + [(e, ")") for _, e in wraps],
                     key=lambda p: p[0], reverse=True)
    fixed = text
    for pos, ch in inserts:
        fixed = fixed[:pos] + ch + fixed[pos:]
    return (
        f"The scope {text!r} has a comparison next to And, Or, Xor or Not "
        f"at the same bracket level. Altium's query language binds And, "
        f"Or, Xor and Not tighter than =, <>, <, >, <= and >=, so it reads "
        f"the comparison against the result of the And rather than as "
        f"written, and the engine raises a script error dialog that stops "
        f"the bridge. Write it as {fixed!r}, or join the terms with && or "
        f"||, which bind after comparisons. Nothing was sent."), fixed


_TRACK_KEYS = frozenset({"x1", "y1", "x2", "y2", "width", "layer", "net",
                         "net_name", "stub"})


def _track_problem(tracks: list) -> str:
    """Why a list of tracks cannot be placed as given, or ''."""
    for n, t in enumerate(tracks):
        if not isinstance(t, dict):
            return f"tracks[{n}] is not a dict"
        unknown = sorted(set(t) - _TRACK_KEYS)
        if unknown:
            return (f"tracks[{n}] has {', '.join(map(repr, unknown))}, which is "
                    f"not read; a track takes {', '.join(sorted(_TRACK_KEYS))}")
        if t.get("net") and t.get("net_name") and t["net"] != t["net_name"]:
            return f"tracks[{n}] names two nets, {t['net']!r} and {t['net_name']!r}"
    return ""


def _scope_refusal(expr: str, **extra: Any) -> Optional[dict[str, Any]]:
    """The reply for a scope Altium would misread, or None to go ahead."""
    reason, fixed = scope_problem(expr)
    if not reason:
        return None
    return {"success": False, "error": "BAD_SCOPE", "reason": reason,
            "suggested_scope": fixed, **extra}


#: The query functions that take a quoted name, as Altium lists them for
#: version 23 (PCB Layout Query Functions: Membership, Attribute and Object
#: Type Checks, Parameters). A later version can have more.
SCOPE_FUNCTIONS = tuple("""
    AsMils AsMM ComponentInLayerClass CompParameterValue ExistsOnLayer
    FootprintParameterValue HasCompParameter HasCompParameterValue
    HasFootprint HasFootprintPad HasFootprintParameter
    HasFootprintParameterValue HasMaskExpansionOnLayer HasPad
    HasParameter HasParameterValue HasViaFeature HasViaType
    InChannelClass InComponent InComponentClass InDifferentialPair
    InDifferentialPairClass InDrillLayerPair InFromTo InFromToClass
    InLayerClass InLayerStackRegion InNamedPolygon InNamedUnion InNet
    InNetClass InPadClass InPolygonClass InRegion InRegionAbsolute
    InRegionRelative InStructureClass InUnion InxSignal InxSignalClass
    IsChamferedRectangularPadOnLayer IsCustomPadShapeOnLayer
    IsLinkedToPadViaLibrary IsLinkedToPadViaTemplate IsNamedPolygon
    IsObjectKind IsOctagonalPadShapeOnLayer IsOvalPadShapeOnLayer
    IsRectangularPadShapeOnLayer IsRoundedRectangularPadShapeOnLayer
    IsRoundPadShapeOnLayer IsSquarePadShapeOnLayer IsxSignal OnGrid
    OnLayer ParameterValue StrToNumber StrToNumberDef TouchesRoom
    WithinRoom
""".split())

_SCOPE_CALL = re.compile(r"'(?:''|[^'])*'|([A-Za-z_]\w*)\s*\(\s*(?=')")


def scope_warning(expr: str) -> str:
    """What to say of a scope that calls a function Altium does not list, or ''.

    Altium takes such a scope without a word and stops later, when it
    evaluates it. MEASURED (AD 23.3): a rule on InPad('U1-9') was created,
    and the next move of a part raised "Undeclared identifier: InPad ...
    Continue execution?" once for each of its pads.
    """
    known = {name.lower(): name for name in SCOPE_FUNCTIONS}
    unknown = [name for name in dict.fromkeys(
        m.group(1) for m in _SCOPE_CALL.finditer(str(expr or "")) if m.group(1))
        if name.lower() not in known.keys() | _SCOPE_LOGIC | _SCOPE_COMPARE]
    if not unknown:
        return ""
    near = {name: [known[n] for n in difflib.get_close_matches(
        name.lower(), list(known), 3, 0.6)] for name in unknown}
    return ("Altium lists no query function " + ", ".join(
        name + (f" (near: {', '.join(found)})" if found else "")
        for name, found in near.items())
        + ". A name it does not know raises a dialog for every object it is "
          "asked about, which stops the bridge: correct the scope before "
          "anything on the board is moved. One pad of a part is "
          "InComponent('U1') And HasFootprintPad('<its footprint>','9').")


#: A Matched Lengths rule's two modes. MEASURED (AD 25.8): the rule's four
#: check flags are one choice in Altium -- the two nets of each pair, or
#: the pairs, xSignals and other nets of the scope against each other.
#: Issue #381.
MATCH_MODES = ("group", "within_pair")

#: The relief angles a Polygon Connect rule takes, in degrees. Altium keeps
#: them as two enum values (45 is 0, 90 is 1).
RELIEF_ANGLES = (45, 90)

#: The object kinds of a Clearance rule's table, by the names the table
#: takes ("Track-SMDPad"). A bare hole has no primitive a script can hand
#: to Altium's GetClearance, so the Hole row is not reachable.
CLEARANCE_KINDS = ("Track", "Arc", "SMDPad", "THPad", "Via", "Fill", "Poly",
                   "Region", "Text")


def clearance_table_spec(cells: dict[str, Any]) -> tuple[str, str]:
    """``{"Track-SMDPad": 4, "Text-*": 3.5}`` as the bridge's
    ``"Track-SMDPad=4;Text-*=3.5"``, and the reason when a cell is wrong."""
    if not isinstance(cells, dict) or not cells:
        return "", "object_clearances_mils is a dict such as {\"Track-SMDPad\": 4}"
    by_name = {k.lower(): k for k in CLEARANCE_KINDS}
    parts = []
    for pair, value in cells.items():
        kinds = str(pair).split("-")
        if len(kinds) != 2:
            return "", f"object_clearances_mils key {pair!r} is two kinds, as 'Track-SMDPad'"
        names = []
        for kind in kinds:
            kind = kind.strip()
            if kind != "*" and kind.lower() not in by_name:
                return "", (f"object_clearances_mils kind {kind!r} is one of "
                            + ", ".join(CLEARANCE_KINDS) + " or '*'")
            names.append("*" if kind == "*" else by_name[kind.lower()])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return "", f"object_clearances_mils {pair!r} is a length in mils, 0 or more"
        parts.append(f"{names[0]}-{names[1]}={float(value):g}")
    return ";".join(parts), ""


def create_rule_params(name: str, rule_type: str = "clearance", value: float = 10,
                       max_value: Optional[float] = None,
                       favored_value: Optional[float] = None,
                       max_uncoupled_length: Optional[float] = None, scope: str = "",
                       net_scope: str = "different_nets", allowed: Optional[bool] = None,
                       connect_style: str = "direct",
                       match_mode: Optional[str] = None) -> dict[str, Any]:
    """pcb.create_design_rule's request, or a refusal (which has no name).

    ``match_mode`` is a Matched Lengths rule's mode, "group" or
    "within_pair"; None keeps Altium's default (group)."""
    if scope:
        refusal = _scope_refusal(scope, created=False)
        if refusal:
            return refusal
    params: dict[str, Any] = {"name": name, "rule_type": rule_type,
                              "value": str(value), "net_scope": net_scope}
    if max_value is not None:
        params["max_value"] = str(max_value)
    if favored_value is not None:
        params["favored_value"] = str(favored_value)
    if max_uncoupled_length is not None:
        params["max_uncoupled_length"] = str(max_uncoupled_length)
    if scope:
        params["scope"] = scope
    if allowed is not None:
        params["allowed"] = "true" if allowed else "false"
    if rule_type in ("polygon_connect", "plane_connect"):
        params["connect_style"] = connect_style
    limit_keys = {
        "length": ("min_length_mils", "max_length_mils"),
        "signal_impedance": ("min_signal_impedance_ohms", "max_signal_impedance_ohms"),
        "flight_time_rising": ("max_flight_time_ns", None),
        "flight_time_falling": ("max_flight_time_ns", None),
    }.get(rule_type)
    if match_mode is not None and rule_type != "matched_lengths":
        return {"ok": False, "reason": "match_mode is for a matched_lengths rule"}
    if rule_type == "matched_lengths":
        if value <= 0:
            return {"ok": False, "reason": "matched_lengths takes a tolerance more than 0 mils"}
        params["matched_tolerance_mils"] = str(value)
        if match_mode is not None:
            if match_mode not in MATCH_MODES:
                return {"ok": False, "reason": "match_mode is "
                        + " or ".join(repr(m) for m in MATCH_MODES)}
            params["matched_mode"] = match_mode
    if limit_keys:
        if value <= 0 and rule_type != "length":
            return {"ok": False, "reason": f"{rule_type} takes a value more than 0"}
        params[limit_keys[0]] = str(value)
        if limit_keys[1] and max_value is not None:
            params[limit_keys[1]] = str(max_value)
    return params


def source_pcblib(library: str) -> Optional[str]:
    """The .PcbLib a footprint is loaded from. An integrated library is
    replaced by its source .PcbLib of the same name, found beside it or up
    to three folders above (an IntLib package builds into "Project Outputs
    for <name>"); None when there is none. Anything else is returned as
    given."""
    import os
    if not library.lower().endswith(".intlib"):
        return library
    stem = os.path.splitext(os.path.basename(library))[0].lower()
    folder = os.path.dirname(library)
    for _ in range(4):
        try:
            for name in os.listdir(folder):
                if name.lower() == stem + ".pcblib":
                    return os.path.join(folder, name)
        except OSError:
            pass
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


#: Altium's internal units per mil.
#: Design > Netlist > Update Free Primitives From Component Pads asks first.
#: MEASURED (AD 25.8): a box titled exactly "Confirm" with this text and
#: Yes / No, raised inside RunProcess, so the handler waits on it.
_FREE_NETS_TITLE = "Confirm"
_FREE_NETS_TEXT = "Update free-primitives nets"
_FREE_NETS_TIMEOUT = 600.0


def _is_free_nets_prompt(title: str, text: str) -> bool:
    """True only for the update's own Confirm box, by title AND text."""
    return (title or "").strip() == _FREE_NETS_TITLE and _FREE_NETS_TEXT in text


def _answer_free_nets_prompt(pid, done, state, poll: float = 0.1) -> None:
    """Press Yes on the update's Confirm box once it shows. Runs in a thread.

    Every dialog of the process is read; Yes is pressed only on one whose
    title is "Confirm" and whose text names the update. Any other dialog is
    left alone, and recorded in ``state["left"]``. Stops when ``done`` is
    set or after one press.
    """
    from ..ui import uia, windows

    passed = set()
    while not done.is_set():
        for dialog in windows.dialogs(pid):
            hwnd = dialog.hwnd
            if hwnd in passed:
                continue
            title = dialog.title or ""
            read = uia.describe_window(hwnd, depth=4, limit=100)
            names = [str(e.get("name", "")) for e in read.get("elements", [])]
            names += [str(getattr(c, "text", "") or "")
                      for c in getattr(dialog, "controls", []) or []]
            text = " ".join(names)
            if (title.strip() == _FREE_NETS_TITLE
                    and _FREE_NETS_TEXT not in text):
                # Altium draws this box's message in owner-drawn panels:
                # neither the controls nor UI Automation expose it, so it
                # is read the way the bridge reads a blocking dialog, by OCR.
                from ..ui import dialog_report
                try:
                    seen = dialog_report.describe_dialog(dialog)
                except Exception:  # unreadable: not known to be ours
                    seen = {}
                text += " " + " ".join(
                    str(t) for t in (seen.get("message") or [])
                    + (seen.get("ocr_text") or []))
            if not _is_free_nets_prompt(title, text):
                passed.add(hwnd)
                state["left"].append(title)
                continue
            pressed = uia.invoke(hwnd, "Yes")
            if not pressed.get("ok"):
                state["reason"] = ("the Confirm box was found but Yes could "
                                   "not be pressed: "
                                   + str(pressed.get("reason", "")))
                return
            state["answered"] = True
            windows.wait_for_close(hwnd, timeout=5.0)
            return
        done.wait(poll)


_COORDS_PER_MIL = 10000


def _outline_vertices(points: list) -> tuple[str, str]:
    """Encode outline vertices for pcb.set_board_shape: ``(text, problem)``.

    A vertex is ``[x, y]`` or a dict with ``x``, ``y`` and optionally
    ``arc_center`` and ``clockwise``; an arc runs from its vertex to the
    next one, so both must lie on its circle. Coordinates go in Altium's
    internal units so an arc's ends meet the neighbouring vertices
    exactly.
    """
    import math

    verts: list[tuple[float, float, Optional[tuple[float, float]], bool]] = []
    for i, p in enumerate(points):
        try:
            if isinstance(p, dict):
                c = p.get("arc_center")
                centre = (float(c[0]), float(c[1])) if c is not None else None
                verts.append((float(p["x"]), float(p["y"]), centre,
                              bool(p.get("clockwise", False))))
            else:
                verts.append((float(p[0]), float(p[1]), None, False))
        except (KeyError, IndexError, TypeError, ValueError):
            return "", f"vertex {i} is not [x, y] or {{x, y, arc_center}}"
    if len(verts) > 1 and verts[0][:2] == verts[-1][:2] and verts[-1][2] is None:
        verts = verts[:-1]
    if len(verts) < 3:
        return "", "a polygon needs three points or more"

    def coord(v: float) -> int:
        return int(round(v * _COORDS_PER_MIL))

    out = []
    for i, (x, y, centre, cw) in enumerate(verts):
        if centre is None:
            out.append(f"{coord(x)},{coord(y)}")
            continue
        nx, ny = verts[(i + 1) % len(verts)][:2]
        cx, cy = centre
        r = math.hypot(x - cx, y - cy)
        r_next = math.hypot(nx - cx, ny - cy)
        if r <= 0 or abs(r - r_next) > 1.0:
            return "", (f"vertex {i}: the arc's ends are {r:.1f} and "
                        f"{r_next:.1f} mil from its centre; both must lie "
                        f"on one circle")
        a_start = math.degrees(math.atan2(y - cy, x - cx)) % 360
        a_end = math.degrees(math.atan2(ny - cy, nx - cx)) % 360
        # Altium draws an arc counter-clockwise from Angle1 to Angle2, both
        # in 0..360, and an Angle2 below Angle1 wraps through 0; an end at
        # 0 is written 360, as Altium writes a quarter ending there.
        a1, a2 = (a_end, a_start) if cw else (a_start, a_end)
        if abs(a2) < 1e-9:
            a2 = 360.0
        out.append(f"{coord(x)},{coord(y)},{coord(cx)},{coord(cy)},"
                   f"{coord(r)},{a1:.6f},{a2:.6f}")
    return ";".join(out), ""


def _outline_ring(outline: Any, step_deg: float = 5.0) -> list[tuple[float, float]]:
    """The board outline from pcb.get_board_outline as one polygon, in mils.

    An arc vertex runs about its centre from its own point to the next
    vertex: counter-clockwise when its point sits at angle1 (Altium draws
    arcs counter-clockwise from angle1 to angle2), clockwise when it sits
    at angle2. Arcs are cut into chords of at most ``step_deg``. Empty when
    the reply carries no usable outline.
    """
    import math

    if not isinstance(outline, dict):
        return []
    verts = outline.get("vertices") or []
    if len(verts) < 3:
        return []
    ring: list[tuple[float, float]] = []
    for i, v in enumerate(verts):
        try:
            x, y = float(v["x"]), float(v["y"])
        except (KeyError, TypeError, ValueError):
            return []
        ring.append((x, y))
        if v.get("kind") != "arc":
            continue
        nxt = verts[(i + 1) % len(verts)]
        cx, cy = float(v["cx"]), float(v["cy"])
        r = math.hypot(x - cx, y - cy)
        a_here = math.degrees(math.atan2(y - cy, x - cx)) % 360
        a1, a2 = float(v["angle1"]) % 360, float(v["angle2"]) % 360

        def near(a: float, b: float) -> bool:
            return abs((a - b + 180) % 360 - 180) < 1.0

        a_next = math.degrees(math.atan2(float(nxt["y"]) - cy,
                                         float(nxt["x"]) - cx)) % 360
        sweep = (a2 - a1) % 360 or 360.0
        ccw = near(a_here, a1) or not near(a_here, a2)
        if not ccw:
            sweep = -sweep
        if not (near(a_here + sweep, a_next)):
            # The vertices disagree with the angles: go the short way round.
            sweep = ((a_next - a_here + 180) % 360) - 180
        n = max(1, int(abs(sweep) // step_deg))
        for k in range(1, n):
            a = math.radians(a_here + sweep * k / n)
            ring.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return ring


def _grid_points(x1: float, y1: float, x2: float, y2: float,
                 spacing: float) -> list[tuple[int, int]]:
    """A ``spacing`` grid over the rectangle, corners in any order."""
    lo_x, hi_x = sorted((x1, x2))
    lo_y, hi_y = sorted((y1, y2))
    spacing = spacing if spacing > 0 else 50
    pts = []
    y = lo_y
    while y <= hi_y:
        x = lo_x
        while x <= hi_x:
            pts.append((int(round(x)), int(round(y))))
            x += spacing
        y += spacing
    return pts


def _inside_ring(p: tuple[float, float], ring: list[tuple[float, float]],
                 margin: float) -> bool:
    """True when ``p`` lies inside the ring and ``margin`` or more from its edge."""
    inside, nearest = _ring_place(p, ring)
    return inside and nearest >= margin


def _near_ring(p: tuple[float, float], ring: list[tuple[float, float]],
               margin: float) -> bool:
    """True when ``p`` lies inside the ring or nearer than ``margin`` to it."""
    inside, nearest = _ring_place(p, ring)
    return inside or nearest < margin


def _ring_place(p: tuple[float, float],
                ring: list[tuple[float, float]]) -> tuple[bool, float]:
    """Whether ``p`` lies inside the ring, and how far from its edge."""
    import math

    x, y = p
    inside = False
    n = len(ring)
    nearest = math.inf
    for i in range(n):
        ax, ay = ring[i]
        bx, by = ring[(i + 1) % n]
        if (ay > y) != (by > y):
            cross = ax + (y - ay) * (bx - ax) / (by - ay)
            if x < cross:
                inside = not inside
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / length2))
        nearest = min(nearest, math.hypot(x - ax - t * dx, y - ay - t * dy))
    return inside, nearest


def _layer_names(layer: str, layers: Any) -> list[str]:
    """The layer names asked for: ``layers`` (a list, or a JSON list sent
    as text, as a client sent it), else the single ``layer``."""
    import json

    if isinstance(layers, str):
        text = layers.strip()
        try:
            layers = json.loads(text) if text.startswith("[") else [
                p for p in (q.strip() for q in text.split(",")) if p]
        except ValueError:
            layers = [text]
    names = [str(n).strip() for n in (layers or []) if str(n).strip()]
    if not names and layer:
        names = [layer]
    return names


#: Altium's text anchors, in its own order (TTextAutoposition).
_TEXT_ANCHORS = (
    "manual", "top_left", "center_left", "bottom_left", "top_center",
    "center", "bottom_center", "top_right", "center_right", "bottom_right",
)


def _text_anchor(value: Any) -> Optional[int]:
    """An anchor name or number to Altium's number, or None."""
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    if text in _TEXT_ANCHORS:
        return _TEXT_ANCHORS.index(text)
    if text.isdigit() and int(text) < len(_TEXT_ANCHORS):
        return int(text)
    return None


#: Board editor display preferences: argument name to Altium's.
_PCB_VIEW_OPTIONS = {
    "show_pad_nets": "ShowPadNets",
    "show_pad_numbers": "ShowPadNumbers",
    "show_via_nets": "ShowViaNets",
    "show_test_points": "ShowTestPoints",
    "single_layer_mode": "SingleLayerMode",
    "show_special_strings": "DisplaySpecialStrings",
    "highlight_in_net_color": "UseNetColorForHighlight",
    "highlight_full": "HighlightFull",
    "highlight_whole_net": "ShowAllPrimitivesInHighlightedNets",
    "show_component_reference_point": "ShowComponentRefPoint",
    "plane_draw_mode": "PlaneDrawMode",
    "pad_types_display": "PadTypesDisplayMode",
    "from_tos_display": "FromTosDisplayMode",
    "layer_name_display": "LayerNameDisplayMode",
    "draft_track_threshold_mils": "DraftTrackThreshold",
    "show_invisible_objects": "ShowInvisibleObjects",
    "transparent_layers": "UseTransparent",
    "clean_redraw": "CleanRedraw",
    "redraw_layer_on_toggle": "RedrawLayerOnToggle",
    "text_as_box_below": "TextToRectSize",
    "pad_net_font": "PadViaFontName",
    "pad_net_min_font_size": "PadViaMinFontSize",
    "pad_net_font_color": "PadViaFontColor",
    "pad_net_font_background": "PadViaFontBkColor",
    "default_truetype_font": "DefaultTTFont",
    "board_area_color": "BoardAreaColor",
    "board_line_color": "BoardLineColor",
    "sheet_area_color": "SheetAreaColor",
    "sheet_line_color": "SheetLineColor",
}

#: Object kinds pcb_view_options draws full, draft or hidden: the script
#: takes each as the option ``DrawMode.<kind>``. Altium keeps one draw
#: mode per kind for the whole editor, not per board.
_PCB_DRAW_MODE_KINDS = ("arc", "fill", "pad", "polygon", "dimension", "text",
                        "track", "via", "coordinate", "region", "body")
_PCB_DRAW_MODES = ("full", "draft", "hidden")
_DRAW_MODE_ARG = "draw_mode_"


def _draw_mode_values(draw_modes: Any) -> tuple[dict[str, str], Optional[dict[str, Any]]]:
    """``draw_modes`` as run_options values (``draw_mode_<kind>``), or a
    refusal when it is not a dict of offered kinds to offered modes.
    Nothing is sent when a refusal comes back."""
    if draw_modes is None:
        return {}, None
    if not isinstance(draw_modes, dict):
        return {}, {"ok": False, "reason": "draw_modes is {kind: full, draft or hidden}"}
    values: dict[str, str] = {}
    for kind, mode in draw_modes.items():
        key = kind.strip().lower() if isinstance(kind, str) else kind
        if key not in _PCB_DRAW_MODE_KINDS:
            return {}, {"ok": False, "reason": (
                f"draw_modes: {kind!r} is not a kind offered; the kinds are "
                + ", ".join(_PCB_DRAW_MODE_KINDS))}
        word = mode.strip().lower() if isinstance(mode, str) else mode
        if word not in _PCB_DRAW_MODES:
            return {}, {"ok": False, "reason": (
                f"draw_modes: {kind} is full, draft or hidden, not {mode!r}")}
        values[_DRAW_MODE_ARG + key] = word
    return values, None


def _draw_modes_out(reply: Any) -> Any:
    """Move the draw modes out of ``options`` into ``draw_modes`` (one per
    kind), and name them ``draw_modes.<kind>`` in ``not_applied`` and
    ``refused``."""
    if not isinstance(reply, dict):
        return reply
    options = reply.get("options")
    if isinstance(options, dict):
        reply["draw_modes"] = {kind: options.pop(_DRAW_MODE_ARG + kind, None)
                               for kind in _PCB_DRAW_MODE_KINDS}
    for key in ("not_applied", "refused"):
        if isinstance(reply.get(key), list):
            reply[key] = ["draw_modes." + k[len(_DRAW_MODE_ARG):]
                          if isinstance(k, str) and k.startswith(_DRAW_MODE_ARG) else k
                          for k in reply[key]]
    return reply


#: The board display units pcb_board_options takes.
_DISPLAY_UNITS = ("mil", "mm", "toggle")

#: Board editor editing preferences: argument name to Altium's.
_PCB_EDIT_OPTIONS = {
    "rotation_step": "RotationStep",
    "undo_levels": "UndoRedoStackSize",
    "protect_locked": "ProtectLockedPrimitives",
    "select_only_visible": "OnlySelectVisible",
    "click_clears_selection": "ClickClearsSelection",
    "double_click_runs_inspector": "DoubleClickRunsInspector",
    "snap_to_centre": "SnapToCentre",
    "allow_duplicate_designators": "DuplicateDesignatorsAllowed",
    "auto_pan": "AutoPan",
    "drag_mode": "DragMode",
    "component_move": "ComponentMoveKind",
    "confirm_delete": "QuestionDelete",
    "confirm_global_edit": "QuestionGlobalChange",
    "confirm_drag": "QuestionDrag",
    "confirm_selection_memory_clear": "ConfirmSelectionMemoryClear",
    "shift_to_select": "MustHoldShiftToSelect",
    "global_edit_includes_arcs": "GlobalEditIncludeArcsWithTracks",
    "pick_nearest_component": "NearestComponent",
    "defaults_permanent": "DefaultPrimsPermanent",
    "check_board_on_load": "ValidateOnLoad",
    "netlist_remove_unconnected_parts": "DeleteUnconnectedComps",
    "netlist_remove_unconnected_objects": "DeleteUnconnectedPrims",
    "netlist_check_footprints": "CheckPatterns",
    "netlist_check_comments": "CheckComments",
    "auto_pan_mode": "AutoPanMode",
    "auto_pan_step": "AutoPanSmallStep",
    "auto_pan_big_step": "AutoPanLargeStep",
    "auto_pan_speed": "AutoPanSpeed",
    "pour_redraw_threshold": "PolygonThreshold",
    "online_drc": "DoOnlineDRC",
}

def _option_number_refusal(counts: dict[str, Any],
                           colors: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A refusal for a whole number below 0 or a colour outside 0 to
    16777215 (Altium's colour number), else None."""
    for key, value in counts.items():
        if value is not None and value < 0:
            return {"ok": False, "reason": f"{key} is 0 or more"}
    for key, value in colors.items():
        if value is not None and not 0 <= value <= 0xFFFFFF:
            return {"ok": False, "reason": f"{key} is a colour from 0 to 16777215"}
    return None


#: Paste and paste-array preferences: argument name to Altium's.
_PCB_PASTE_OPTIONS = {
    "paste_same_net": "Paste_InSameNet",
    "paste_same_class": "Paste_InSameClass",
    "paste_same_layer": "Paste_OnSameLayer",
    "paste_same_designator": "Paste_HasSameDesignator",
    "repeat_count": "RepeatCountDefault",
    "repeat_increment": "RepeatInc",
    "repeat_circular": "RepeatCircular",
    "repeat_angle": "RepeatDegrees",
    "repeat_rotate": "RepeatRotateItem",
    "repeat_x_mils": "RepeatX",
    "repeat_y_mils": "RepeatY",
}

#: Board editor routing preferences: argument name to Altium's.
_PCB_ROUTE_OPTIONS = {
    "route_mode": "InteractiveRouteMode",
    "plow_through_pours": "PlowThroughPolygons",
    "auto_via": "AutoVia",
    "shove_depth": "PlaceShoveDepth",
    "lock_pre_routes": "LockPreRoutes",
    "delete_dead_ends": "DeleteDeadEnds",
    "smart_track_ends": "UseSmartTrackEnds",
}

#: The board's Gerber settings: argument name to Altium's.
_GERBER_OPTIONS = {
    "units": "GerberUnits",
    "decimals": "GerberDecs",
    "sort_output": "SortOutput",
    "software_arcs": "UseSoftwareArcs",
    "centre_on_film": "CenterPhotoPlots",
    "embed_apertures": "EmbedApertures",
    "panelize": "Panelize",
    "g54": "G54",
    "relief_shapes_allowed": "ReliefShapesAllowed",
    "flash_pads_only": "PadsFlashOnly",
    "flash_all_fills": "FlashAllFills",
    "plus_tolerance_mils": "PlusTol",
    "minus_tolerance_mils": "MinusTol",
    "film_x_mils": "FilmSizeX",
    "film_y_mils": "FilmSizeY",
    "border_mils": "BorderSize",
    "max_aperture_mils": "MaxAperSize",
}

#: The board's print settings: argument name to Altium's.
_PRINT_OPTIONS = {
    "scale": "Scale",
    "scale_to_fit_page": "ScaleToFitPage",
    "x_correction": "XCorrect",
    "y_correction": "YCorrect",
    "show_holes": "ShowHoles",
    "printer_fonts": "UsePrinterFonts",
    "software_arcs": "UseSoftwareArcs",
    "pad_nets": "PlotPadNets",
    "pad_numbers": "PlotPadNumbers",
    "border_mils": "cBorderSize",
    "composite_type": "CompositeType",
    "batch_type": "BatchType",
}

#: The Testpoint Style rule settings pcb_set_rule_properties takes, and
#: whether each is a switch (else a length in mils).
_TESTPOINT_SETTINGS = {
    "min_size_mils": False, "max_size_mils": False, "preferred_size_mils": False,
    "min_hole_mils": False, "max_hole_mils": False, "preferred_hole_mils": False,
    "grid_mils": False, "grid_tolerance_mils": False, "min_spacing_mils": False,
    "body_clearance_mils": False, "edge_clearance_mils": False,
    "under_component": True, "use_grid": True,
}


async def _teardrop_count(bridge) -> Optional[int]:
    """Teardrop objects on the active board; None if any count failed."""
    total = 0
    for kind in ("eRegionObject", "eTrackObject", "eArcObject"):
        reply = await bridge.send_command_async(
            "generic.get_object_count",
            {"object_type": kind, "scope": "active_doc", "filter": "TearDrop=true"})
        if not isinstance(reply, dict) or not isinstance(reply.get("count"), int):
            return None
        total += reply["count"]
    return total


async def _teardrops(action: str, scope: str,
                     options: dict[str, Optional[bool]]) -> dict[str, Any]:
    """Run the Teardrops dialog for ``action`` (Add or Remove)."""
    from ..ui.dialog_answer import Check, Press
    from .answering import send_answering
    where = {"all": "All", "selected": "Selected only"}.get(scope.strip().lower())
    if where is None:
        return {"ok": False, "reason": "scope is 'all' or 'selected'"}
    steps = [Check(action), Check(where)]
    steps += [Check(label, bool(on)) for label, on in options.items() if on is not None]
    steps += [Check("Generate report", False), Press("OK", closes=True)]
    bridge = get_bridge()
    before = await _teardrop_count(bridge)
    # Altium does not run the Teardrops command while the board is in 3D
    # view: no dialog came up and the call returned as if it had worked.
    view = await bridge.send_command_async("generic.switch_view", {"mode": "2d"})
    if isinstance(view, dict) and view.get("success") is False:
        return view
    result, driven = await send_answering(
        bridge, "pcb.teardrops", {}, "Teardrops", steps)
    if not isinstance(result, dict):
        return result
    result["teardrops_before"] = before
    result["teardrops_after"] = await _teardrop_count(bridge)
    result["view"] = "2d"
    if driven is not None:
        result["dialog"] = driven
        result.pop("note", None)
        if not driven.get("appeared", True):
            result["ok"] = False
            result["reason"] = ("the Teardrops dialog did not come up, so nothing "
                                "was " + ("added" if action == "Add" else "removed"))
    return result


async def _rule_edit(tool: str, args: dict[str, Any], command: str,
                     params: dict[str, Any]) -> Any:
    """Run a command that edits design rules and log what it changed."""
    from ..export.drc_rules import logged_rule_edit

    bridge = get_bridge()
    result = await logged_rule_edit(
        bridge, tool, args, lambda: bridge.send_command_async(command, params))
    warning = " ".join(filter(None, (
        scope_warning(params.get(key, "")) for key in ("scope", "scope1", "scope2"))))
    if warning and isinstance(result, dict):
        result["scope_warning"] = warning
    return result



def _pour_choice(index: Any, name: str) -> Optional[dict[str, Any]]:
    """A refusal when neither a valid index nor a name picks a pour."""
    if index is not None and (
            isinstance(index, bool) or not isinstance(index, int) or index < 0):
        return {"ok": False, "reason": "index counts from 0"}
    if index is None and not name.strip():
        return {"ok": False,
                "reason": "give the pour's name or its index "
                          "(pcb_get_polygons lists both)"}
    return None


def _pour_left(result: Any) -> Any:
    """A pour placed with ``pour=False``, with what has to follow.

    MEASURED (AD 23.3.1): nine pours placed so all answered poured false,
    and the next read had all nine poured, two of them with no copper:
    Altium pours them after the reply, in an order of its own.
    """
    if isinstance(result, dict) and result.get("pour_skipped"):
        result["next_step"] = (
            "Altium may still pour it after this reply. Once every pour is "
            "placed: pcb_repour_polygons with clean_first=true, then "
            "pcb_get_polygons to see the copper of each")
    return result


def _pours_without_copper(result: Any) -> Any:
    """pcb.get_polygons, with a warning for pours that hold no copper."""
    if not isinstance(result, dict):
        return result
    empty = [p for p in result.get("polygons") or [] if isinstance(p, dict)
             and p.get("poured") and p.get("copper_pieces") == 0]
    if empty:
        named = ", ".join(f"{p.get('name') or '(no name)'} (index {p.get('index')}, "
                          f"{p.get('layer')})" for p in empty[:20])
        result["warning"] = (
            f"{len(empty)} poured polygon(s) hold no copper: {named}. Another pour "
            "can have filled their area first: pcb_repour_polygons with "
            "clean_first=true, then read again")
    return result


def _same_place(a: dict, b: dict) -> bool:
    """Whether two pcb.get_components rows share one position, side and rotation."""
    if any(c.get(k) is None for c in (a, b) for k in ("x", "y")):
        return False
    turn = (float(a.get("rotation") or 0) - float(b.get("rotation") or 0)) % 360
    return (abs(float(a["x"]) - float(b["x"])) < 0.01
            and abs(float(a["y"]) - float(b["y"])) < 0.01
            and a.get("layer") == b.get("layer")
            and min(turn, 360 - turn) < 0.01)


def _pour_params(index: Optional[int], name: str) -> dict[str, Any]:
    """The bridge's pour selector: index and / or the trimmed name."""
    ask: dict[str, Any] = {}
    if index is not None:
        ask["index"] = str(index)
    if name.strip():
        ask["name"] = name.strip()
    return ask

def _violation_names_net(violation: dict, net: str) -> bool:
    """Whether a stored violation concerns ``net``: a primitive on it, or the
    text in the description or name."""
    on = {str((violation.get(p) or {}).get("net") or "").casefold()
          for p in ("primitive1", "primitive2")}
    return (net.casefold() in on
            or any(net in str(violation.get(k) or "") for k in ("description", "name")))


#: Each page walks the board again, so a net's violations are read in few.
_VIOLATION_PAGE = 2000


async def _violations_on_net(bridge, net: str, offset: int, limit: int) -> dict[str, Any]:
    """The stored violations that concern ``net``, paged. Altium's side
    filters on the text alone, and a violation's text need not name its net,
    so all of them are read and matched here."""
    found: list[dict] = []
    read = 0
    while True:
        page = await bridge.send_command_async(
            "pcb.get_clearance_violations",
            {"limit": _VIOLATION_PAGE, **({"offset": read} if read else {})}, timeout=90.0)
        rows = page.get("violations") or []
        read += len(rows)
        found += [v for v in rows if _violation_names_net(v, net)]
        if not rows or not page.get("has_more"):
            break
    shown = found[offset:offset + limit]
    return {**page, "violation_count": len(found), "violations_stored": read,
            "offset": offset, "limit": limit, "returned": len(shown),
            "has_more": offset + len(shown) < len(found), "violations": shown}


def register_pcb_tools(mcp):
    """Register PCB tools with the MCP server."""

    @mcp.tool()
    async def pcb_get_nets() -> dict[str, Any]:
        """Get all unique net names from the active PCB board.

        Returns:
            Dictionary with "nets" array of net name strings and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_nets", {})
        return result

    @mcp.tool()
    async def pcb_focus_board(board_path: str) -> dict[str, Any]:
        """Make a specific PCB the focused/current board.

        When several PcbDocs are open, the other PCB tools
        (`pcb_get_components`, `pcb_delete_object`, `pcb_delete_net`,
        `pcb_plan_placement`, `design_visual_review`, …) operate on the
        *focused* board, and `app_set_active_document` does NOT reliably set
        that for a PcbDoc. Call this first to point them all at the board
        you mean. (`pcb_place_components` already accepts `board_path`
        directly.)

        Args:
            board_path: Absolute path to the .PcbDoc to focus.

        Returns:
            Dict with ``focused`` and the resolved ``board`` file name.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.focus_board", {"board_path": board_path}
        )

    @mcp.tool()
    async def pcb_set_view_configuration(name: str = "",
                                         board_path: str = "") -> dict[str, Any]:
        """Switch a board's view configuration, e.g. "Altium 3D Black".

        Sets the PCB Standard toolbar's view configuration combo (the one
        showing "Altium Standard 2D") through the interface, and reads it
        back, so a pick that did not take is reported.

        Args:
            name: The configuration as the combo lists it. Omit it to
                read the current one; a name not on the list is refused
                with the names that are.
            board_path: Focus this .PcbDoc first. Omit it to act on the
                board already in front.
        """
        import os

        from ..ui import menu
        from .uiauto import _altium_pid

        pid, problem = _altium_pid(reads_only=not name)
        if problem is not None:
            return problem
        bridge = get_bridge()
        if board_path:
            focused = await bridge.send_command_async(
                "pcb.focus_board", {"board_path": board_path})
            if not (focused or {}).get("focused", True):
                return {"ok": False, "reason": "could not focus that board",
                        "focus": focused}

        async def front() -> str:
            doc = await bridge.send_command_async(
                "application.get_active_document", {"front": "true"})
            return (doc or {}).get("file_path") or ""

        def same(a: str, b: str) -> bool:
            return (os.path.normcase(os.path.normpath(a))
                    == os.path.normcase(os.path.normpath(b)))

        # The combo belongs to whichever board is in front, and another
        # session can bring a different one forward between the focus and
        # the click: measured, a switch meant for a scratch board landed
        # on another session's board. So the front board is checked just
        # before and named afterwards.
        before = await front()
        if board_path and not same(before, board_path):
            return {"ok": False, "front_document": before, "reason": (
                f"{board_path} is not the board in front, so the toolbar "
                "would change another one. Nothing was changed")}
        result = menu.set_view_configuration(pid, name)
        after = await front()
        result["front_document"] = before
        if after and not same(after, before):
            result["ok"] = False
            result["warning"] = (
                f"the board in front changed from {before} to {after} "
                "during the switch, so the change may have landed on "
                f"{after}. Read it with no name to see")
        return result

    @mcp.tool()
    async def pcb_delete_net(
        nets: Optional[list[str]] = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Delete nets from the active PCB.

        By default only empty nets go, e.g. strays left after deleting
        components. A net with connections is skipped unless
        ``force=True``, which orphans its pads and tracks.

        Args:
            nets: Specific net names to delete. Omit (or pass an empty
                list) to sweep ALL empty nets on the board.
            force: Also delete nets that still have connected primitives
                (orphans them). Default False.

        A net name with a comma is refused, since the list travels comma
        separated and ``VCC,GND`` would delete VCC and GND.

        Returns:
            Dict with ``deleted`` (count removed), ``skipped_connected``
            (count), and ``skipped_nets`` (names skipped because still
            connected). Or ``{"ok": False, "reason": ...}`` if a name
            contains a comma, in which case nothing is sent.
        """
        wanted = [str(n).strip() for n in (nets or []) if str(n).strip()]
        unsendable = [n for n in wanted if "," in n]
        if unsendable:
            return {
                "ok": False,
                "reason": (
                    f"these net names contain a comma and cannot be sent: "
                    f"{unsendable}. The list travels as one "
                    "comma-separated field, so each would arrive as two "
                    "names, and a fragment can match a real net: "
                    "'VCC,GND' becomes 'VCC' and 'GND'. Delete them "
                    "individually through the Altium UI."
                ),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.delete_nets",
            {
                "nets": ",".join(payload_safe(n) for n in wanted),
                "force": "true" if force else "false",
            },
        )

    @mcp.tool()
    async def pcb_get_net_classes(members: bool = True) -> dict[str, Any]:
        """Get all net classes on the active PCB, with the nets in each.

        Members are found by asking each class about every net, so on a
        big board ``members=False`` is quicker when only names are needed.

        Args:
            members: Read each class's nets (default). False returns the
                class names only.

        Returns:
            Dictionary with "net_classes" (each with name, super_class and,
            when members are read, "nets", "member_count" and
            "probe_errors"), "count" (built-in superclasses included),
            "user_class_count" (without them) and "members_read". A class with
            probe_errors above 0 may have more nets than listed.
        """
        bridge = get_bridge()
        params = {} if members else {"members": False}
        reply = await bridge.send_command_async(
            "pcb.get_net_classes", params, timeout=90.0)
        # Altium's built-in superclasses (All Nets) count in ``count``;
        # the classes someone made are counted apart.
        if isinstance(reply, dict) and isinstance(reply.get("net_classes"), list):
            reply["user_class_count"] = sum(
                1 for c in reply["net_classes"]
                if isinstance(c, dict) and not c.get("super_class"))
        return reply

    @mcp.tool()
    async def pcb_create_net_class(
        name: str,
        nets: str | list[str],
    ) -> dict[str, Any]:
        """Create a net class (or add nets to an existing one) on the active PCB.

        Args:
            name: Name for the net class (e.g., "PowerNets", "HighSpeed")
            nets: Net names to add, as a list or comma-separated
                  (e.g., "VCC,GND,3V3")

        Returns:
            Dictionary with class_name, class_created (bool), nets_added
            count and ``unknown_nets``: names the board has no net for,
            which are not added
        """
        if isinstance(nets, (list, tuple)):
            nets = ",".join(str(n).strip() for n in nets)
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.create_net_class",
            {"name": name, "nets": nets},
        )
        return result

    @mcp.tool()
    async def pcb_get_component_classes(members: bool = True) -> dict[str, Any]:
        """Get all component classes on the active PCB, with the parts in each.

        Members are found by asking each class about every component, so on
        a big board ``members=False`` is quicker when only names are needed.

        Args:
            members: Read each class's designators (default). False returns
                the class names only.

        Returns:
            Dictionary with "component_classes" (each with name, super_class
            and, when members are read, "components", "member_count" and
            "probe_errors"), "count" (built-in superclasses included),
            "user_class_count" (without them) and "members_read". A class
            with probe_errors above 0 may have more parts than listed.
        """
        bridge = get_bridge()
        params = {} if members else {"members": False}
        reply = await bridge.send_command_async(
            "pcb.get_component_classes", params, timeout=90.0)
        if isinstance(reply, dict) and isinstance(reply.get("component_classes"), list):
            reply["user_class_count"] = sum(
                1 for c in reply["component_classes"]
                if isinstance(c, dict) and not c.get("super_class"))
        return reply

    @mcp.tool()
    async def pcb_create_component_class(
        name: str,
        components: str | list[str],
    ) -> dict[str, Any]:
        """Create a component class (or add parts to an existing one) on the active PCB.

        Each part is added by designator and read back. A designator that
        is not on the board is listed in "not_found" and not added. The
        built-in classes (All Components, Top Side Components...) are
        refused: Altium fills them itself.

        Args:
            name: Name of the component class (e.g. "DirectConnect")
            components: Designators to add, as a list or comma-separated
                (e.g. "C50,C58")

        Returns:
            Dictionary with class_name, class_created (bool),
            components_added, already_members, not_found and not_added
            (parts that did not read back as members).
        """
        if isinstance(components, (list, tuple)):
            components = ",".join(str(c).strip() for c in components)
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.create_component_class",
            {"name": name, "components": components},
        )

    async def _reduce_class(name: str, kind: str, **params: Any) -> dict[str, Any]:
        if kind not in ("net", "component"):
            return {"ok": False, "reason": "kind is net or component"}
        if not name.strip():
            return {"ok": False, "reason": "name is required"}
        return await get_bridge().send_command_async(
            "pcb.reduce_class", {"name": name.strip(), "kind": kind, **params})

    @mcp.tool()
    async def pcb_remove_from_class(
        name: str,
        members: str | list[str],
        kind: str = "net",
    ) -> dict[str, Any]:
        """Take nets out of a net class, or parts out of a component class.

        The nets and parts stay on the board, and so does the class, even
        when its last member goes (pcb_delete_class removes it).

        Args:
            name: The class, as pcb_get_net_classes or
                pcb_get_component_classes gives it.
            members: Net names or designators, as a list or comma-separated.
            kind: "net" (default) or "component".

        Returns:
            Dictionary with class_name, ``removed``, ``not_members`` (not
            in the class or not on the board) and ``not_removed`` (still
            read back as members). A built-in class is refused.
        """
        if isinstance(members, (list, tuple)):
            if any("," in str(m) for m in members):
                return {"ok": False, "reason": "a name cannot hold a comma"}
            members = ",".join(str(m).strip() for m in members)
        if not members.strip(" ,"):
            return {"ok": False, "reason": "members is empty"}
        return await _reduce_class(name, kind, members=members)

    @mcp.tool()
    async def pcb_delete_class(name: str, kind: str = "net") -> dict[str, Any]:
        """Delete a net class or a component class from the active PCB.

        Its nets or parts stay. A rule that names the class then matches
        nothing: pcb_get_design_rules shows the scopes. A class the
        schematic declares comes back with the next board update.

        Args:
            name: The class, as pcb_get_net_classes or
                pcb_get_component_classes gives it.
            kind: "net" (default) or "component".

        Returns:
            Dictionary with class_name and ``deleted`` (read back). A
            built-in class is refused.
        """
        return await _reduce_class(name, kind, delete="true")

    @mcp.tool()
    async def pcb_create_nets_from_list(nets: list[str]) -> dict[str, Any]:
        """Create net objects on the active PCB for names not already there.

        Part of the scripted netlist transfer (see pcb_build_from_project,
        which runs it). Names already on the board are counted, not
        duplicated.

        Args:
            nets: Net names to ensure exist (e.g. from the compiled
                netlist). Duplicates and empty strings are ignored.

        Returns:
            Dict with ``created`` and ``existing`` counts.
        """
        names: list[str] = []
        seen: set[str] = set()
        for n in nets:
            s = str(n).strip()
            if s and s not in seen:
                seen.add(s)
                names.append(s)
        if not names:
            return {"error": "No valid net names", "created": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.create_nets_from_list", {"nets": "|".join(names)}
        )

    @mcp.tool()
    async def pcb_bind_pad_nets(bindings: list[dict[str, Any]]) -> dict[str, Any]:
        """Assign component pads to existing board nets, batch in ONE call.

        Part of the scripted netlist transfer (see pcb_build_from_project).
        Each binding sets the net of a placed part's pads of that name (all
        of them: a shield or tab is often several pads with one number).
        The net must already exist; a binding to a missing net fails.

        Keep rows for the same designator adjacent; it is faster.

        Args:
            bindings: List of dicts, each with ``designator`` (e.g. "U1"),
                ``pin`` (pad name, e.g. "3" or "A1"), ``net``.

        Returns:
            Dict with ``bound`` (pads) / ``failed`` (bindings) counts plus
            ``missing_components`` / ``missing_pads`` / ``missing_nets``
            name lists (each capped at 50 entries).
        """
        encoded = _encode_bindings_param(bindings)
        if not encoded:
            keys = sorted({k for b in bindings or [] if isinstance(b, dict) for k in b})
            return {"error": "No valid bindings: each needs designator, pin and net"
                    + (f" (given {', '.join(keys)})" if keys else ""), "bound": 0}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.bind_pad_nets", {"bindings": encoded}
        )

    @mcp.tool()
    async def pcb_build_from_project(
        netlist_csv_path: str = "",
    ) -> dict[str, Any]:
        """Build the PCB's net set and pad connectivity from the netlist.

        The scripted stand-in for the ECO's netlist transfer: creates the
        missing nets and binds every pad from the compiled netlist, in two
        calls. It does NOT place footprints: place parts with
        `pcb_place_components` first, then run this, then check with
        `proj_compare_sch_pcb`.

        Args:
            netlist_csv_path: Optional path to a tabular netlist CSV
                written by ``proj_export_netlist(net_format="tabular")``
                (``component,pin,pin_name,net`` rows). Empty (default) =
                pull the compiled netlist from the open project directly.

        Returns:
            Dict with ``components`` (distinct designators in the
            netlist), ``nets_created``, ``nets_existing``, ``pads_bound``,
            ``failed``, plus the ``missing_components`` /
            ``missing_pads`` / ``missing_nets`` lists from the bind step.
            ``pins_on_several_nets``: pins the project has on more than one
            net (two parts sharing a designator); the pad gets the first.
        """
        from pathlib import Path

        shared: list[Any] = []
        if netlist_csv_path:
            p = Path(netlist_csv_path)
            if not p.is_file():
                return {"error": f"netlist CSV not found: {netlist_csv_path}",
                        "pads_bound": 0}
            parsed = parse_tabular_netlist(p.read_text(encoding="utf-8-sig"))
            if not parsed["ok"]:
                return {"error": parsed["reason"], "pads_bound": 0}
            nodes = parsed["nodes"]
        else:
            bridge = get_bridge()
            data = await bridge.send_command_async(
                "project.get_nets", {"limit": "100000"}
            )
            shared = (data.get("conflicts") or []) if isinstance(data, dict) else []
            pins = data.get("pins", []) if isinstance(data, dict) else []
            nodes = []
            for pin_rec in pins:
                comp = str(pin_rec.get("component", "")).strip()
                pin = str(pin_rec.get("pin", "")).strip()
                pin_name = str(pin_rec.get("pin_name", "")).strip()
                net = str(pin_rec.get("net", "")).strip()
                if comp and pin and net:
                    nodes.append((comp, pin, pin_name, net))

        if not nodes:
            return {"error": "netlist has no pin-net nodes (is the "
                    "project compiled / the CSV non-empty?)",
                    "pads_bound": 0}

        work = derive_netlist_build(nodes)
        bridge = get_bridge()
        net_result = await bridge.send_command_async(
            "pcb.create_nets_from_list", {"nets": "|".join(work["nets"])}
        )
        bind_result = await bridge.send_command_async(
            "pcb.bind_pad_nets",
            {"bindings": _encode_bindings_param(work["bindings"])},
        )
        return {
            "components": len(work["components"]),
            "nets_created": net_result.get("created", 0),
            "nets_existing": net_result.get("existing", 0),
            "pads_bound": bind_result.get("bound", 0),
            "failed": bind_result.get("failed", 0),
            "missing_components": bind_result.get("missing_components", []),
            "missing_pads": bind_result.get("missing_pads", []),
            "missing_nets": bind_result.get("missing_nets", []),
            # A pad takes one net: these pins are on more than one.
            **({"pins_on_several_nets": shared} if shared else {}),
        }

    @mcp.tool()
    async def pcb_find_dominant_rule(
        object1: str,
        object2: str = "",
        rule_name: str = "",
        rule_kind: Optional[int] = None,
    ) -> dict[str, Any]:
        """Which rule Altium itself applies to an object, or a pair of objects.

        Altium's own resolution (scopes and priorities), the rule DRC and
        the router use, not a reading of the scope text. Use it to check a
        rule really reaches the copper it was written for.

        Args:
            object1: "U1" a part, "U1.3" pad 3 of U1, or "net:GND" a net.
            object2: A second object, for a rule between two objects
                (clearance, for example). Empty for a one-object rule.
            rule_name: Any rule of the kind wanted (pcb_get_design_rules
                lists them); its kind is used. Or give rule_kind.
            rule_kind: The rule kind number, as pcb_get_design_rules
                reports it.

        Returns:
            ``found`` and ``rule`` (``name``, ``kind``, ``priority``,
            ``enabled``, ``scope1``, ``scope2``, ``descriptor``).
        """
        if not object1.strip():
            return {"ok": False, "reason": "object1 is required"}
        if not rule_name.strip() and rule_kind is None:
            return {"ok": False, "reason": "give rule_name or rule_kind"}
        params: dict[str, Any] = {"object1": object1.strip()}
        if object2.strip():
            params["object2"] = object2.strip()
        if rule_name.strip():
            params["rule_name"] = rule_name.strip()
        elif rule_kind is not None:
            params["rule_kind"] = str(int(rule_kind))
        return await get_bridge().send_command_async("pcb.find_dominant_rule", params)

    @mcp.tool()
    async def pcb_measure_clearance(object1: str, object2: str) -> dict[str, Any]:
        """How far apart two board objects are, and whether that breaks a rule.

        The edge-to-edge distance Altium measures between the two
        (PrimPrimDistance), the clearance rule Altium itself applies to the
        pair (its own scope and priority resolution) and Altium's own check
        of that rule against the pair (ActualCheck): the same resolution and
        the same check the online DRC makes, for one pair, without a DRC run.

        Args:
            object1: "U1.3" pad 3 of U1, or "<type>:<filter>" for a free
                primitive in the generic filter grammar, e.g.
                "track:Layer=TopLayer|X1=100|Y1=200|X2=300|Y2=200" or
                "via:Net=GND|X=1200|Y=800". The filter must match exactly
                one object. Net=, Component=, X1/Y1 or BoundsLeft/
                BoundsBottom find it at once; X=/Y= alone check every
                object of the type (seconds on a busy board). A whole component ("U1") or a net ("net:GND") is
                refused: a distance needs one primitive.
            object2: The second object, in the same forms.

        Returns:
            ``distance_mils``, ``distance_mm``, ``touching`` (distance 0),
            ``rule`` (``name``, ``kind``, ``priority``, ``enabled``,
            ``scope1``, ``scope2``, ``descriptor``; null when no clearance
            rule applies), ``gap_mm`` (the rule's gap, null when unknown)
            and ``violation`` (false when no rule applies). With no rule,
            ``scoped_rule`` is the clearance rule whose two scopes take the
            pair anyway, with ``scoped_gap_mm``, ``net_scope_matches`` (false
            when its net scope leaves the pair out, as for two objects with
            no net on a different-nets rule) and ``below_scoped_gap``.
        """
        if not object1.strip() or not object2.strip():
            return {"ok": False, "reason": "object1 and object2 are required"}
        params: dict[str, Any] = {"object1": object1.strip(),
                                  "object2": object2.strip()}
        return await get_bridge().send_command_async("pcb.measure_clearance", params)

    @mcp.tool()
    async def pcb_check_rule_scope(
        rule_name: str,
        object1: str,
        object2: str = "",
    ) -> dict[str, Any]:
        """Whether a rule's scopes take in an object, or a pair of objects.

        Altium's own test of the rule's scope queries against the real
        objects, before priorities: the check that a rule written as
        InNet('VBUS') really matches the VBUS pads.

        Args:
            rule_name: The rule.
            object1: "U1", "U1.3" or "net:GND".
            object2: A second object, for a two-scope rule.

        Returns:
            ``scope1_includes_object1``, ``scope2_includes_object2``,
            ``applies`` (Altium's unary or binary scope check), ``unary``
            and the rule's summary.
        """
        if not rule_name.strip() or not object1.strip():
            return {"ok": False, "reason": "rule_name and object1 are required"}
        params: dict[str, Any] = {"rule_name": rule_name.strip(),
                                  "object1": object1.strip()}
        if object2.strip():
            params["object2"] = object2.strip()
        return await get_bridge().send_command_async("pcb.rule_scope_check", params)

    @mcp.tool()
    async def pcb_clean_net(net: str) -> dict[str, Any]:
        """Run Altium's own clean-up on one net's routing.

        It splits tracks where others meet them and removes nothing.
        Reports the net's track, arc and via count before and after.
        There is no script undo.

        Args:
            net: The net name.

        Returns:
            ``routing_before`` and ``routing_after``.
        """
        if not net.strip():
            return {"ok": False, "reason": "net is required"}
        return await get_bridge().send_command_async("pcb.clean_net", {"net": net.strip()})

    @mcp.tool()
    async def pcb_get_drill_pairs() -> dict[str, Any]:
        """List the board's drill layer pairs.

        Returns:
            ``count`` and ``pairs``: ``index``, ``low_layer``,
            ``high_layer``, ``description``, ``backdrill``,
            ``plot_drill_drawing``, ``plot_drill_guide``.
        """
        return await get_bridge().send_command_async("pcb.get_drill_pairs", {})

    @mcp.tool()
    async def pcb_set_drill_pair(
        index: int,
        backdrill: Optional[bool] = None,
        plot_drill_drawing: Optional[bool] = None,
        plot_drill_guide: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Mark a drill pair as a backdrill, and choose whether its drill
        drawing and drill guide are plotted.

        Args:
            index: The pair, from pcb_get_drill_pairs.
            backdrill, plot_drill_drawing, plot_drill_guide: True or
                False; omit to leave as it is.

        Returns:
            ``pair``, read back after the write.
        """
        params: dict[str, Any] = {"index": str(index)}
        for key, value in (("backdrill", backdrill),
                           ("plot_drill_drawing", plot_drill_drawing),
                           ("plot_drill_guide", plot_drill_guide)):
            if value is not None:
                params[key] = "true" if value else "false"
        if len(params) == 1:
            return {"ok": False, "reason": "give at least one setting"}
        return await get_bridge().send_command_async("pcb.set_drill_pair", params)

    @mcp.tool()
    async def pcb_export_component_3d(designator: str, out_path: str) -> dict[str, Any]:
        """Write a placed part's 3D model to a STEP file.

        The part's own bodies as placed on the board, through Altium.

        Args:
            designator: The part, e.g. "U3".
            out_path: Full path of the .step file.

        Returns:
            ``written`` (a new file is at out_path) and ``reported``
            (what Altium said).
        """
        import os
        if not designator.strip():
            return {"ok": False, "reason": "designator is required"}
        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        return await get_bridge().send_command_async(
            "pcb.save_component_model",
            {"designator": designator.strip(), "out_path": out_path}, timeout=120.0)

    @mcp.tool()
    async def pcb_get_xsignals() -> dict[str, Any]:
        """List the board's xSignals with their lengths.

        An xSignal is a signal path from pin to pin that may run through
        series parts (a resistor or an AC-coupling capacitor), so a bus
        can be length-matched across them.

        Returns:
            ``count`` and ``xsignals``: ``name``, ``length_mils``,
            ``routed_length_mils``, ``unrouted_length_mils``,
            ``delay_ps`` (Altium's figure, from the stack-up),
            ``node_count``, ``track_count``, ``via_count`` and ``path``
            (the pins and parts it runs through, as Altium names them).
        """
        return await get_bridge().send_command_async("pcb.get_xsignals", {})

    @mcp.tool()
    async def pcb_create_xsignals(
        pins: list[str],
        class_name: str = "",
    ) -> dict[str, Any]:
        """Create xSignals between pins, through any series parts.

        Altium works out the paths between the pins given, the same as
        its Create xSignals command, and can put the new xSignals in an
        xSignal class for length-matching rules.

        Args:
            pins: At least two pins as "U1.3" (designator.pad).
            class_name: Optional xSignal class to put them in.

        Returns:
            ``count_before``, ``count_after``, ``created`` (the new
            xSignals, as pcb_get_xsignals lists them),
            ``class_assigned`` (every new xSignal read back as a member of
            the class) and ``not_in_class`` (the ones that were not).
        """
        items = [p.strip() for p in (pins or []) if p and p.strip()]
        if len(items) < 2:
            return {"ok": False, "reason": "give at least two pins"}
        bad = [p for p in items if "." not in p.strip(".") or "\t" in p]
        if bad:
            return {"ok": False, "reason": f"pins are 'U1.3': {', '.join(bad)}"}
        params: dict[str, Any] = {"pins": "\t".join(items)}
        if class_name.strip():
            params["class_name"] = class_name.strip()
        return await get_bridge().send_command_async(
            "pcb.create_xsignals", params, timeout=120.0)

    @mcp.tool()
    async def pcb_find_same_package(designator: str = "") -> dict[str, Any]:
        """Find placed parts that share a package, as Altium judges it.

        Useful before copying a layout between repeated channels: parts
        with the same package can take each other's placement.

        Args:
            designator: One part, to list the parts with its package.
                Empty lists every group of two or more.

        Returns:
            With a designator: ``footprint`` and ``same_package``.
            Without: ``groups`` (``footprint``, ``count``,
            ``designators``), ``group_count``, ``parts_examined`` and
            ``parts_without_hash``.
        """
        params: dict[str, Any] = {}
        if designator.strip():
            params["designator"] = designator.strip()
        return await get_bridge().send_command_async(
            "pcb.find_same_package", params, timeout=120.0)

    @mcp.tool()
    async def pcb_auto_position_text(
        designators: Optional[list[str]] = None,
        name_position: Optional[str] = None,
        comment_position: Optional[str] = None,
    ) -> dict[str, Any]:
        """Put parts' designator and comment back in Altium's automatic
        positions, or at a chosen anchor.

        With no position given, Altium re-places both texts at each
        part's current anchor (a part set to manual stays). Altium moves
        only text that is shown: a hidden designator or comment takes
        the anchor and keeps its place (``name_shown`` /
        ``comment_shown`` in the reply). Unlike pcb_autoplace_silkscreen,
        this does not look for clearance.

        Args:
            designators: The parts. ``None`` means every part.
            name_position, comment_position: One of manual, top_left,
                center_left, bottom_left, top_center, center,
                bottom_center, top_right, center_right, bottom_right
                (the part's own frame, so a rotated part turns them),
                or Altium's number 0 to 9.

        Returns:
            ``parts``, ``not_found`` and ``changed`` (each part's
            anchors, shown flags and text positions ``before`` and
            ``after``, the first 200).
        """
        params: dict[str, Any] = {}
        items = [d.strip() for d in (designators or []) if d and d.strip()]
        if designators is not None and not items:
            return {"ok": False, "reason": "designators is empty"}
        if items:
            params["designators"] = "\t".join(items)
        for key, value in (("name_position", name_position),
                           ("comment_position", comment_position)):
            if value is None:
                continue
            anchor = _text_anchor(value)
            if anchor is None:
                return {"ok": False, "reason": f"{key} is one of "
                        + ", ".join(_TEXT_ANCHORS) + " or 0 to 9"}
            params[key] = str(anchor)
        return await get_bridge().send_command_async(
            "pcb.auto_position_text", params, timeout=120.0)

    @mcp.tool()
    async def pcb_delete_xsignals(
        names: Optional[list[str]] = None,
        all: bool = False,
    ) -> dict[str, Any]:
        """Delete xSignals by name, or all of them.

        Args:
            names: xSignal names, as pcb_get_xsignals lists them (any case).
            all: Delete every xSignal on the board.

        Returns:
            ``count_before``, ``count_after`` and ``deleted`` (names).
        """
        items = [n.strip() for n in (names or []) if n and n.strip()]
        if all and items:
            return {"ok": False, "reason": "give names or all, not both"}
        if not all and not items:
            return {"ok": False, "reason": "give names, or all=True"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a name cannot hold a tab"}
        params: dict[str, Any] = {"all": "true"} if all else {"names": "\t".join(items)}
        return await get_bridge().send_command_async(
            "pcb.delete_xsignals", params, timeout=120.0)

    @mcp.tool()
    async def pcb_add_drill_pair(low_layer: str, high_layer: str) -> dict[str, Any]:
        """Add a drill layer pair between two copper layers, for blind and
        buried vias.

        Args:
            low_layer, high_layer: Layer names as the board shows them
                ("Top Layer", "Mid-Layer 1", ...).

        Returns:
            ``count_before``, ``count_after`` and ``pairs`` (as
            pcb_get_drill_pairs lists them).
        """
        if not low_layer.strip() or not high_layer.strip():
            return {"ok": False, "reason": "low_layer and high_layer are required"}
        if low_layer.strip().lower() == high_layer.strip().lower():
            return {"ok": False, "reason": "low_layer and high_layer are the same"}
        return await get_bridge().send_command_async(
            "pcb.add_drill_pair",
            {"low_layer": low_layer.strip(), "high_layer": high_layer.strip()})

    @mcp.tool()
    async def pcb_net_display(
        nets: Optional[list[str]] = None,
        show_connections: Optional[bool] = None,
        loop_removal: Optional[bool] = None,
        use_net_color: Optional[bool] = None,
        show_jumpers: Optional[bool] = None,
        color: str = "",
        from_project: bool = False,
    ) -> dict[str, Any]:
        """Read, or set, whether nets show their connection lines,
        whether loop removal applies to them, their net colour and
        whether they draw in it, and whether their jumpers show.

        ``color`` with ``use_net_color=True`` draws nets in your colour;
        ``from_project=True`` gives each net its project colour
        (proj_net_color) so board and schematic highlight alike.

        Args:
            nets: Net names; with from_project and no nets, every net on
                the board.
            show_connections: Show (True) or hide (False) their
                connection lines; omit to leave as they are.
            loop_removal: Loop removal on or off; omit to leave.
            use_net_color: Draw the net in its own net colour on the
                board; omit to leave.
            show_jumpers: Show the net's jumpers; omit to leave.
            color: "#RRGGBB" to give the nets this colour; empty to leave.
            from_project: Give each net its project colour and draw it in
                it; a net the project gives no colour is listed in
                ``no_project_color`` and left as it is.

        Returns:
            ``board``, ``project`` (with from_project), ``nets``
            (``connections_shown``, ``loop_removal``, ``use_net_color``,
            ``color`` as "#RRGGBB", ``jumpers_shown`` and
            ``in_differential_pair``, read back), ``no_project_color`` and
            ``not_found``.
        """
        items = [n.strip() for n in (nets or []) if n and n.strip()]
        if not items and not from_project:
            return {"ok": False, "reason": "nets is required"}
        if color.strip() and from_project:
            return {"ok": False, "reason": "give color or from_project, not both"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a net name cannot hold a tab"}
        params: dict[str, Any] = {"nets": "\t".join(items)}
        for key, value in (("show_connections", show_connections),
                           ("loop_removal", loop_removal),
                           ("use_net_color", use_net_color),
                           ("show_jumpers", show_jumpers)):
            if value is not None:
                params[key] = "true" if value else "false"
        if color.strip():
            hexpart = color.strip().lstrip("#")
            if len(hexpart) != 6 or any(c not in "0123456789abcdefABCDEF" for c in hexpart):
                return {"ok": False, "reason": "color is #RRGGBB"}
            r_, g_, b_ = (int(hexpart[i:i + 2], 16) for i in (0, 2, 4))
            params["color"] = str(r_ | (g_ << 8) | (b_ << 16))
        if from_project:
            params["from_project"] = "true"
        reply = await get_bridge().send_command_async("pcb.net_display", params)
        # Altium keeps colours as blue, green, red bytes.
        for entry in (reply.get("nets") if isinstance(reply, dict) else None) or []:
            if isinstance(entry, dict) and isinstance(entry.get("color"), int):
                bgr = entry["color"]
                entry["color"] = "#%02X%02X%02X" % (bgr & 0xFF, (bgr >> 8) & 0xFF,
                                                    (bgr >> 16) & 0xFF)
        return reply

    @mcp.tool()
    async def pcb_set_grids(
        snap_x: Optional[float] = None,
        snap_y: Optional[float] = None,
        track: Optional[float] = None,
        via: Optional[float] = None,
        visible: Optional[float] = None,
        visible_big: Optional[float] = None,
        dot_grid: Optional[bool] = None,
        visible_big_factor: Optional[float] = None,
        snap_unit: Optional[str] = None,
        visible_unit: Optional[str] = None,
        visible_big_unit: Optional[str] = None,
        fine_color: Optional[str] = None,
        coarse_color: Optional[str] = None,
        fine_style: Optional[str] = None,
        coarse_style: Optional[str] = None,
        display_unit: Optional[str] = None,
    ) -> dict[str, Any]:
        """Read, or set, the active board's grids, in mils, and their look.

        Call with nothing to read. A .PcbLib in front is acted on, never
        another open board. Every value set is read back, and any
        that did not take is listed in ``not_applied``. The grid for
        moving parts (``component_x`` / ``component_y``) is read only: it
        follows the snap grid. obj_set_grid is the schematic's grid.

        Args:
            snap_x: Snap grid across.
            snap_y: Snap grid up.
            track: Grid for routing tracks.
            via: Grid for placing vias.
            visible: The fine visible grid.
            visible_big: The coarse visible grid.
            dot_grid: Draw the visible grid as dots (True) or lines.
            visible_big_factor: The coarse visible grid as a multiple of
                the snap grid (Altium's grid editor offers 2, 5 and 10).
                The fine one's (``visible_factor``) is read only.
            snap_unit / visible_unit / visible_big_unit: "mm" or "mil",
                the unit each grid is shown and stepped in.
            fine_color / coarse_color: "#RRGGBB", the colour of the fine
                and the coarse visible grid.
            fine_style / coarse_style: "lines", "dots" or "none" (not
                drawn). dot_grid sets the fine style too: give one.
            display_unit: "mm" or "mil", the grid's own unit (the grid
                editor's Units), which snap_unit does not set.

        Returns:
            ``snap_x``, ``snap_y``, ``component_x``, ``component_y``,
            ``track``, ``via``, ``visible``, ``visible_big``,
            ``visible_factor``, ``visible_big_factor``, ``snap_unit``,
            ``visible_unit``, ``visible_big_unit``, ``dot_grid``,
            ``fine_color``, ``coarse_color``, ``fine_style``,
            ``coarse_style``, ``display_unit`` (with Altium's number,
            ``display_unit_raw``), ``document`` and ``not_applied``.
        """
        params: dict[str, Any] = {}
        for key, value in (("snap_x", snap_x), ("snap_y", snap_y),
                           ("track", track), ("via", via), ("visible", visible),
                           ("visible_big", visible_big)):
            if value is None:
                continue
            if value <= 0:
                return {"ok": False, "reason": f"{key} is more than 0 mils"}
            params[key] = repr(float(value))
        if dot_grid is not None:
            params["dot_grid"] = "true" if dot_grid else "false"
        if visible_big_factor is not None:
            if visible_big_factor <= 0:
                return {"ok": False, "reason": "visible_big_factor is more than 0"}
            params["visible_big_factor"] = repr(float(visible_big_factor))
        for key, value in (("snap_unit", snap_unit), ("visible_unit", visible_unit),
                           ("visible_big_unit", visible_big_unit),
                           ("display_unit", display_unit)):
            if value is None:
                continue
            if value.strip().lower() not in ("mm", "mil"):
                return {"ok": False, "reason": f"{key} is mm or mil"}
            params[key] = value.strip().lower()
        for key, value in (("fine_color", fine_color), ("coarse_color", coarse_color)):
            if value is None:
                continue
            digits = value.strip().lstrip("#")
            if len(digits) != 6 or any(c not in "0123456789abcdefABCDEF" for c in digits):
                return {"ok": False, "reason": f"{key} is #RRGGBB"}
            params[key] = "#" + digits.upper()
        for key, value in (("fine_style", fine_style), ("coarse_style", coarse_style)):
            if value is None:
                continue
            if value.strip().lower() not in ("lines", "dots", "none"):
                return {"ok": False, "reason": f"{key} is lines, dots or none"}
            params[key] = value.strip().lower()
        if dot_grid is not None and fine_style is not None:
            return {"ok": False, "reason": "dot_grid sets the fine style: give fine_style or dot_grid"}
        if not params:
            # A read: said as one, so the bridge does not record the board
            # as edited by it.
            params["action"] = "read"
        return await get_bridge().send_command_async("pcb.set_grids", params)

    @mcp.tool()
    async def pcb_view_options(
        show_pad_nets: Optional[bool] = None,
        show_pad_numbers: Optional[bool] = None,
        show_via_nets: Optional[bool] = None,
        show_test_points: Optional[bool] = None,
        single_layer_mode: Optional[bool] = None,
        show_special_strings: Optional[bool] = None,
        highlight_in_net_color: Optional[bool] = None,
        highlight_full: Optional[bool] = None,
        highlight_whole_net: Optional[bool] = None,
        show_component_reference_point: Optional[bool] = None,
        plane_draw_mode: Optional[int] = None,
        pad_types_display: Optional[int] = None,
        from_tos_display: Optional[int] = None,
        layer_name_display: Optional[int] = None,
        draft_track_threshold_mils: Optional[float] = None,
        show_invisible_objects: Optional[bool] = None,
        transparent_layers: Optional[bool] = None,
        clean_redraw: Optional[bool] = None,
        redraw_layer_on_toggle: Optional[bool] = None,
        text_as_box_below: Optional[int] = None,
        pad_net_font: Optional[str] = None,
        pad_net_min_font_size: Optional[int] = None,
        pad_net_font_color: Optional[int] = None,
        pad_net_font_background: Optional[int] = None,
        default_truetype_font: Optional[str] = None,
        board_area_color: Optional[int] = None,
        board_line_color: Optional[int] = None,
        sheet_area_color: Optional[int] = None,
        sheet_line_color: Optional[int] = None,
        draw_modes: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """Read, or set, how the board editor draws a board: net names
        and numbers on pads and vias, test points, single layer mode,
        special strings shown as their values, and net highlighting.

        These are Altium's own preferences and apply to every board. A
        board or .PcbLib must be open. Call with nothing to read; every
        option set is read back.

        Args:
            show_pad_nets: Net names on pads.
            show_pad_numbers: Pad numbers on pads.
            show_via_nets: Net names on vias.
            show_test_points: Mark test points.
            single_layer_mode: Show only the current layer.
            show_special_strings: Show special strings as their values.
            highlight_in_net_color: Highlight a net in its own colour.
            highlight_full: Highlight with a solid fill.
            highlight_whole_net: Highlight every object of the net.
            show_component_reference_point: Mark each part's origin.
            plane_draw_mode: How internal planes are drawn (Altium's
                number: read the current one first).
            pad_types_display: How pad types are shown (Altium's number).
            from_tos_display: How connection lines are drawn (Altium's
                number).
            layer_name_display: How layer names are shown on the layer
                tabs (Altium's number).
            draft_track_threshold_mils: Tracks narrower than this are
                drawn in outline in draft mode.
            show_invisible_objects: Draw objects on hidden layers too.
            transparent_layers: Draw layers see-through.
            clean_redraw: Clear the view before each redraw.
            redraw_layer_on_toggle: Redraw when a layer is switched.
            text_as_box_below: Text smaller than this many pixels is
                drawn as a box.
            pad_net_font: Font of the net names and numbers drawn on pads
                and vias; pad_net_min_font_size the smallest size it is
                drawn at.
            pad_net_font_color / pad_net_font_background: Its colours.
            default_truetype_font: TrueType font new board text starts
                with.
            board_area_color, board_line_color, sheet_area_color,
                sheet_line_color: Colours of the board area and outline
                and of the sheet area and border.
                Colours are Altium's numbers: red + 256 * green +
                65536 * blue, 0 to 16777215.
            draw_modes: {kind: "full" | "draft" | "hidden"}; kinds arc,
                fill, pad, polygon, dimension, text, track, via,
                coordinate, region, body. Editor-wide (every open board
                and library, not saved): read it first, put it back.

        Returns:
            ``options`` (each option by these names), ``draw_modes``
            (every kind), ``changed``, ``not_applied``, ``refused`` and
            ``unknown``.
        """
        draw_values, refusal = _draw_mode_values(draw_modes)
        if refusal:
            return refusal
        refusal = _option_number_refusal({
            "text_as_box_below": text_as_box_below,
            "pad_net_min_font_size": pad_net_min_font_size}, {
            "pad_net_font_color": pad_net_font_color,
            "pad_net_font_background": pad_net_font_background,
            "board_area_color": board_area_color, "board_line_color": board_line_color,
            "sheet_area_color": sheet_area_color, "sheet_line_color": sheet_line_color})
        if refusal:
            return refusal
        names = dict(_PCB_VIEW_OPTIONS)
        names.update({_DRAW_MODE_ARG + kind: "DrawMode." + kind
                      for kind in _PCB_DRAW_MODE_KINDS})
        reply = await run_options("pcb.editor_options", names, {
            "show_pad_nets": show_pad_nets, "show_pad_numbers": show_pad_numbers,
            "show_via_nets": show_via_nets, "show_test_points": show_test_points,
            "single_layer_mode": single_layer_mode,
            "show_special_strings": show_special_strings,
            "highlight_in_net_color": highlight_in_net_color,
            "highlight_full": highlight_full,
            "highlight_whole_net": highlight_whole_net,
            "show_component_reference_point": show_component_reference_point,
            "plane_draw_mode": plane_draw_mode,
            "pad_types_display": pad_types_display,
            "from_tos_display": from_tos_display,
            "layer_name_display": layer_name_display,
            "draft_track_threshold_mils": None if draft_track_threshold_mils is None
            else float(draft_track_threshold_mils),
            "show_invisible_objects": show_invisible_objects,
            "transparent_layers": transparent_layers, "clean_redraw": clean_redraw,
            "redraw_layer_on_toggle": redraw_layer_on_toggle,
            "text_as_box_below": text_as_box_below, "pad_net_font": pad_net_font,
            "pad_net_min_font_size": pad_net_min_font_size,
            "pad_net_font_color": pad_net_font_color,
            "pad_net_font_background": pad_net_font_background,
            "default_truetype_font": default_truetype_font,
            "board_area_color": board_area_color, "board_line_color": board_line_color,
            "sheet_area_color": sheet_area_color, "sheet_line_color": sheet_line_color,
            **draw_values})
        return _draw_modes_out(reply)

    @mcp.tool()
    async def pcb_edit_options(
        rotation_step: Optional[float] = None,
        protect_locked: Optional[bool] = None,
        select_only_visible: Optional[bool] = None,
        click_clears_selection: Optional[bool] = None,
        double_click_runs_inspector: Optional[bool] = None,
        snap_to_centre: Optional[bool] = None,
        allow_duplicate_designators: Optional[bool] = None,
        auto_pan: Optional[bool] = None,
        drag_mode: Optional[int] = None,
        component_move: Optional[int] = None,
        confirm_delete: Optional[bool] = None,
        confirm_global_edit: Optional[bool] = None,
        confirm_drag: Optional[bool] = None,
        confirm_selection_memory_clear: Optional[bool] = None,
        shift_to_select: Optional[bool] = None,
        global_edit_includes_arcs: Optional[bool] = None,
        pick_nearest_component: Optional[bool] = None,
        defaults_permanent: Optional[bool] = None,
        check_board_on_load: Optional[bool] = None,
        netlist_remove_unconnected_parts: Optional[bool] = None,
        netlist_remove_unconnected_objects: Optional[bool] = None,
        netlist_check_footprints: Optional[bool] = None,
        netlist_check_comments: Optional[bool] = None,
        auto_pan_mode: Optional[int] = None,
        auto_pan_step: Optional[int] = None,
        auto_pan_big_step: Optional[int] = None,
        auto_pan_speed: Optional[int] = None,
        pour_redraw_threshold: Optional[int] = None,
        online_drc: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Read, or set, how the board editor behaves while editing.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back. ``undo_levels`` is read only.

        Args:
            rotation_step: Degrees per rotate (Space), 0 or more.
            protect_locked: Locked objects cannot be moved or deleted.
            select_only_visible: Selection takes visible objects only.
            click_clears_selection: A click on empty space clears the
                selection.
            double_click_runs_inspector: Double-click opens the
                Inspector instead of the properties.
            snap_to_centre: Objects are picked up by their centre.
            allow_duplicate_designators: Parts may share a designator.
            auto_pan: Pan the view when dragging to its edge.
            drag_mode: What follows a dragged track (Altium's number).
            component_move: What a moved part takes with it (Altium's
                number).
            confirm_delete / confirm_global_edit / confirm_drag /
                confirm_selection_memory_clear: Ask before a delete, a
                change to many objects, dragging a selection, or clearing
                a selection memory.
            shift_to_select: Objects are picked only with Shift held.
            global_edit_includes_arcs: A change to tracks takes arcs along.
            pick_nearest_component: A click picks the nearest component.
            defaults_permanent: Object defaults stay as set, not taken
                from the last object placed.
            check_board_on_load: Check a board's objects when it opens.
            netlist_remove_unconnected_parts /
                netlist_remove_unconnected_objects: A netlist load removes
                components the netlist leaves out, and copper on no net.
            netlist_check_footprints / netlist_check_comments: A netlist
                load checks footprints and comments.
            auto_pan_mode: How the view pans at its edge (Altium's
                number); auto_pan_step, auto_pan_big_step (Shift held)
                and auto_pan_speed its steps and speed.
            pour_redraw_threshold: Pours of more pieces than this are drawn
                as outlines while they are edited.
            online_drc: Altium's Online DRC preference (PCB Editor >
                General): every object placed or changed is checked as it
                goes. Switching it off speeds up bulk edits a lot; read it
                first and put it back afterwards.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        if rotation_step is not None and rotation_step < 0:
            return {"ok": False, "reason": "rotation_step is 0 or more"}
        refusal = _option_number_refusal({
            "drag_mode": drag_mode, "component_move": component_move,
            "auto_pan_mode": auto_pan_mode, "auto_pan_step": auto_pan_step,
            "auto_pan_big_step": auto_pan_big_step, "auto_pan_speed": auto_pan_speed,
            "pour_redraw_threshold": pour_redraw_threshold}, {})
        if refusal:
            return refusal
        return await run_options("pcb.editor_options", _PCB_EDIT_OPTIONS, {
            "rotation_step": None if rotation_step is None else float(rotation_step),
            "protect_locked": protect_locked,
            "select_only_visible": select_only_visible,
            "click_clears_selection": click_clears_selection,
            "double_click_runs_inspector": double_click_runs_inspector,
            "snap_to_centre": snap_to_centre,
            "allow_duplicate_designators": allow_duplicate_designators,
            "auto_pan": auto_pan, "drag_mode": drag_mode,
            "component_move": component_move,
            "confirm_delete": confirm_delete, "confirm_global_edit": confirm_global_edit,
            "confirm_drag": confirm_drag,
            "confirm_selection_memory_clear": confirm_selection_memory_clear,
            "shift_to_select": shift_to_select,
            "global_edit_includes_arcs": global_edit_includes_arcs,
            "pick_nearest_component": pick_nearest_component,
            "defaults_permanent": defaults_permanent,
            "check_board_on_load": check_board_on_load,
            "netlist_remove_unconnected_parts": netlist_remove_unconnected_parts,
            "netlist_remove_unconnected_objects": netlist_remove_unconnected_objects,
            "netlist_check_footprints": netlist_check_footprints,
            "netlist_check_comments": netlist_check_comments,
            "auto_pan_mode": auto_pan_mode, "auto_pan_step": auto_pan_step,
            "auto_pan_big_step": auto_pan_big_step, "auto_pan_speed": auto_pan_speed,
            "pour_redraw_threshold": pour_redraw_threshold,
            "online_drc": online_drc})

    @mcp.tool()
    async def pcb_paste_options(
        paste_same_net: Optional[bool] = None,
        paste_same_class: Optional[bool] = None,
        paste_same_layer: Optional[bool] = None,
        paste_same_designator: Optional[bool] = None,
        repeat_count: Optional[int] = None,
        repeat_increment: Optional[str] = None,
        repeat_circular: Optional[bool] = None,
        repeat_angle: Optional[float] = None,
        repeat_rotate: Optional[bool] = None,
        repeat_x_mils: Optional[float] = None,
        repeat_y_mils: Optional[float] = None,
    ) -> dict[str, Any]:
        """Read, or set, what the board editor keeps when pasting, and
        its paste array (Paste Special > Paste Array): how many
        instances, how designators step, and a line or circle of them.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back.

        Args:
            paste_same_net / paste_same_class / paste_same_layer /
                paste_same_designator: Pasted objects keep their net,
                classes, layer and designators.
            repeat_count: How many instances a paste array places.
            repeat_increment: How each instance's designator steps, e.g.
                "1".
            repeat_circular: Lay the instances on a circle instead of a
                line.
            repeat_angle: Degrees between instances on a circle.
            repeat_rotate: Turn each instance on a circle with it.
            repeat_x_mils / repeat_y_mils: Step between instances in a
                line; may be negative.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        refusal = _option_number_refusal({"repeat_count": repeat_count}, {})
        if refusal:
            return refusal
        if repeat_angle is not None and repeat_angle < 0:
            return {"ok": False, "reason": "repeat_angle is 0 or more"}
        reply = await run_options("pcb.editor_options", _PCB_PASTE_OPTIONS, {
            "paste_same_net": paste_same_net, "paste_same_class": paste_same_class,
            "paste_same_layer": paste_same_layer,
            "paste_same_designator": paste_same_designator,
            "repeat_count": repeat_count, "repeat_increment": repeat_increment,
            "repeat_circular": repeat_circular,
            "repeat_angle": None if repeat_angle is None else float(repeat_angle),
            "repeat_rotate": repeat_rotate,
            # Altium keeps the steps at 10000 to the mil (measured: 1000 mils
            # read 10000000).
            "repeat_x_mils": None if repeat_x_mils is None else float(repeat_x_mils) * 10000,
            "repeat_y_mils": None if repeat_y_mils is None else float(repeat_y_mils) * 10000})
        options = reply.get("options") if isinstance(reply, dict) else None
        if isinstance(options, dict):
            for key in ("repeat_x_mils", "repeat_y_mils"):
                if isinstance(options.get(key), (int, float)):
                    options[key] = options[key] / 10000
        return reply

    @mcp.tool()
    async def pcb_route_options(
        route_mode: Optional[int] = None,
        plow_through_pours: Optional[bool] = None,
        auto_via: Optional[bool] = None,
        shove_depth: Optional[int] = None,
        lock_pre_routes: Optional[bool] = None,
        delete_dead_ends: Optional[bool] = None,
        smart_track_ends: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Read, or set, the board editor's routing preferences.

        These are Altium's own preferences and apply to every board. A
        board must be open. Call with nothing to read; every option set
        is read back.

        Args:
            route_mode: The interactive routing conflict mode (Altium's
                number: ignore, walkaround, push ...; read it first).
            plow_through_pours: Route through pours rather than around.
            auto_via: Add a via when the routing layer changes.
            shove_depth: How far placement may push other parts.
            lock_pre_routes: Keep existing routes when re-routing.
            delete_dead_ends: Remove track stubs left after a reroute.
            smart_track_ends: Track ends follow the connection they make.

        Returns:
            ``options`` (each option by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        for key, value in (("route_mode", route_mode), ("shove_depth", shove_depth)):
            if value is not None and value < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        return await run_options("pcb.editor_options", _PCB_ROUTE_OPTIONS, {
            "route_mode": route_mode, "plow_through_pours": plow_through_pours,
            "auto_via": auto_via, "shove_depth": shove_depth,
            "lock_pre_routes": lock_pre_routes,
            "delete_dead_ends": delete_dead_ends,
            "smart_track_ends": smart_track_ends})

    @mcp.tool()
    async def pcb_grow_pour(
        name: str = "", distance_mils: float = 0,
        index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Move a pour's outline out by a distance all round, or in with a
        negative distance, as Altium's own Grow does: to pull a pour back
        from the board edge or spread it to a new keepout.

        The copper is not repoured: call pcb_repour_polygons afterwards.

        Args:
            name: The pour's name (pcb_get_polygons lists them). It must
                belong to one pour only (AMBIGUOUS_NAME lists the
                candidates); give ``index`` too to pick one of them.
            distance_mils: How far to move the outline; negative shrinks.
            index: The pour's index, alone or with the name (the pour
                there must then carry it).

        Returns:
            ``name``, ``index``, ``distance_mils``, ``bounds_before`` and
            ``bounds_after`` (left, bottom, right, top in mils).
        """
        refused = _pour_choice(index, name)
        if refused:
            return refused
        if distance_mils == 0:
            return {"ok": False, "reason": "distance_mils is not 0"}
        ask = _pour_params(index, name)
        ask["distance_mils"] = repr(float(distance_mils))
        return await get_bridge().send_command_async("pcb.grow_pour", ask)

    @mcp.tool()
    async def pcb_plane_connections(
        designator: str = "", pad: str = "", kind: str = "", net: str = "",
        limit: int = 500,
    ) -> dict[str, Any]:
        """How pads and vias meet the internal planes.

        Per object: the connection the board's rules give it (relief,
        direct or none) with the relief and clearance values, the ruling
        rule names, ``manual_reliefs`` (a hand-edited thermal relief; the
        rule's values do not show one) and ``plane_contacts``: the planes
        the object really passes through, each with the plane's net (on
        a split plane, the region under the object) and ``joins`` (same net) -- an SMD pad has none, a hole spans every
        plane, a blind / buried via only the planes it reaches.

        Use it to check that a power pad or via joins its plane, and that
        a signal via only clears the planes it passes.

        Args:
            designator: One part's pads, e.g. "U1".
            pad: One pad name of that part; empty lists every pad.
            kind: Without a designator, "via" for the board's free vias or
                "pad" for its free pads.
            net: Only objects on this net.
            limit: Most objects reported (``truncated`` says when more
                matched; ``matched`` counts them all).

        Returns:
            ``plane_layers``, ``planes`` (layer, name, net), ``matched``,
            ``truncated`` and ``pads`` or ``vias``, each with ``net``,
            ``connection`` (``rule_style`` is Altium's number), the relief
            values in mils, ``rule``, ``clearance_rule``,
            ``manual_reliefs`` and ``plane_contacts``; free objects also
            carry ``x`` / ``y`` in mils from the board origin.
        """
        kind = kind.strip().lower()
        if not designator.strip() and kind not in ("via", "pad"):
            return {"ok": False,
                    "reason": 'designator is required, or kind="via" / "pad" '
                              "for the free vias / pads"}
        params: dict[str, Any] = {}
        if designator.strip():
            params["designator"] = designator.strip()
            if pad.strip():
                params["pad"] = pad.strip()
        else:
            params["kind"] = kind
        if net.strip():
            params["net"] = net.strip()
        if limit != 500:
            params["limit"] = str(int(limit))
        reply = await get_bridge().send_command_async("pcb.plane_connections", params)
        if isinstance(reply, dict):
            for item in (reply.get("pads") or []) + (reply.get("vias") or []):
                style = item.get("rule_style")
                # Measured on AD 26.11 by switching the rule.
                item["connection"] = {0: "relief", 1: "direct", 2: "none"}.get(style, str(style))
        return reply

    def _relief_target(designator: str, pad: str, x: Optional[float],
                       y: Optional[float], kind: str = "pad",
                       layer: str = "", footprint: str = "") -> dict[str, str]:
        params: dict[str, str] = {}
        if footprint.strip():
            params["footprint_name"] = footprint.strip()
        if kind.strip().lower() == "via":
            params["kind"] = "via"
        if layer.strip():
            params["layer"] = layer.strip()
        if designator.strip():
            params["designator"] = designator.strip()
        if pad.strip():
            params["pad"] = pad.strip()
        if x is not None and y is not None and not designator.strip():
            params["x"] = repr(float(x))
            params["y"] = repr(float(y))
        return params

    @mcp.tool()
    async def pcb_pad_relief(
        designator: str = "", pad: str = "", x: Optional[float] = None,
        y: Optional[float] = None, style: str = "", spokes: int = 0,
        width: Optional[float] = None, gap: Optional[float] = None,
        rotation: int = 0, custom: Optional[bool] = None, read_spokes: bool = False,
        kind: str = "pad", layer: str = "", footprint: str = "",
    ) -> dict[str, Any]:
        """Read or set ONE pad's or free via's own thermal relief.

        This is the pad's Properties > Thermal Relief, not a design rule.
        With a PcbLib in front it acts on a footprint's pad or via instead
        (the current footprint, or ``footprint``), which carries the relief
        onto every board the footprint is placed on.
        With no value given it reads; with any value it writes the pad
        (thru-hole pads per layer, as vias) and reads it back. The pour shows a pad's own
        relief only where the polygon connect rule lets the pad decide;
        repour afterwards (pcb_repour_polygons).

        Args:
            designator: The part, e.g. "C12"; empty for a free pad.
            pad: The pad name, e.g. "1"; a free pad by name or by x / y.
            x: A free pad's centre in mils from the board origin (with y).
            y: See x.
            style: "rule" (drop the pad's own values), "relief", "direct"
                or "none" (no connection).
            spokes: Standard spokes, 2 or 4.
            width: Spoke (conductor) width in mils.
            gap: Air gap in mils.
            rotation: Standard spokes at 45 or 90 degrees.
            custom: False switches custom spokes off; set them with
                pcb_pad_relief_spokes.
            read_spokes: Also list the custom spoke points. Marks the
                board modified (one undo step): a spoke is added and
                removed first, as reading a list never made stops the
                script.
            kind: "via" for a free via, named by x / y. A simple via has
                one record for every layer; on a top-middle-bottom via the
                record reached is the MIDDLE one (every inner layer) --
                ``record_scope`` in the reply says which.
            layer: For a via or a thru-hole pad: which layer's spoke list
                and outline to read ("top" by default, "mid", "bottom" or a
                layer name). A thru-hole pad's record behaves like a via's
                (``mode`` / ``record_scope`` in the reply). On a simple
                stack ONE spoke list serves every layer (``spoke_scope``
                "all layers"); a top-middle-bottom stack has one each for
                top, inner and bottom, a full stack one per copper layer,
                planes included ("per layer").
            footprint: With a PcbLib in front: the footprint to act on
                (made current); empty = the current one. x / y are then
                mils from the library's origin.

        Returns:
            The pad (``x`` / ``y``, ``layer``, ``side``, ``pad_rotation``,
            ``shape``, ``net``), its relief (``defined`` rule / manual,
            ``style``, ``spokes``, ``width``, ``gap``, ``rotation``,
            ``custom``), ``manual_reliefs``, the relief ``outline``
            (segments: a line's start, or an arc's centre / radius /
            angles) and, when read, ``custom_spokes``.
        """
        params = _relief_target(designator, pad, x, y, kind, layer, footprint)
        values: dict[str, str] = {}
        if style.strip():
            values["style"] = style.strip().lower()
        if spokes:
            values["spokes"] = str(int(spokes))
        if width is not None:
            values["width"] = repr(float(width))
        if gap is not None:
            values["gap"] = repr(float(gap))
        if rotation:
            values["rotation"] = str(int(rotation))
        if custom is not None:
            values["custom"] = "true" if custom else "false"
        params.update(values)
        params["action"] = "set" if values else "read"
        if read_spokes and not values:
            params["read_spokes"] = "true"
        return await get_bridge().send_command_async("pcb.pad_relief", params)

    @mcp.tool()
    async def pcb_pad_relief_spokes(
        spokes: Union[list[str], str], designator: str = "", pad: str = "",
        x: Optional[float] = None, y: Optional[float] = None, frame: str = "pad",
        width: Optional[float] = None, gap: Optional[float] = None,
        dry_run: bool = False, kind: str = "pad", layer: str = "",
        footprint: str = "",
    ) -> dict[str, Any]:
        """Place ONE pad's or free via's custom relief spokes, by direction.

        Replaces the pad's custom spoke list and switches the pad to its
        own relief with custom spokes. Each spoke is resolved from the
        pad's relief outline, read in the same call; a spoke the outline
        cannot carry is refused with the reason and nothing is written.
        The pour shows the spokes only where the polygon connect rule
        lets the pad decide; repour afterwards.

        Args:
            spokes: A list (or comma-separated text) of: a side "N", "E",
                "S", "W", optionally with an offset from -1 to +1 along it
                ("N:+0.5"; + is east on N / S and north on E / W; 1 puts
                the spoke's edge at the end of the straight part); a
                corner "NE", "SE", "SW", "NW"; an angle in degrees
                ("30"; 0 = east, counter-clockwise), the way for round
                pads and oblong ends; or "segment:fraction" ("3:0" = the
                start vertex of outline segment 3), the exact point, for
                a custom pad's corners. A spoke leaves square to the
                outline at its point; one on a concave corner is refused.
                tool_guide "custom relief spokes" says where each lands.
            designator: The part, e.g. "C12"; empty for a free pad.
            pad: The pad name; a free pad by name or by x / y.
            x: A free pad's centre in mils from the board origin (with y).
            y: See x.
            frame: "pad" (the names turn with the pad) or "board" (north
                is the top of the screen).
            width: Spoke width in mils (also the offset limit's width).
            gap: Air gap in mils.
            dry_run: Only resolve where each spoke would go.
            kind: "via" for a free via, named by x / y.
            layer: For a via or a thru-hole pad: the layer whose spoke list is replaced
                ("top" by default, "mid" for every inner layer of a
                top-middle-bottom via, "bottom", or a layer name); the
                other layers keep theirs. Width and gap go to the via's
                record (see pcb_pad_relief ``record_scope``).
            footprint: With a PcbLib in front: the footprint whose pad or
                via is meant (see pcb_pad_relief).

        Returns:
            ``planned`` (per spoke: ``segment``, ``fraction`` and the
            board point ``x`` / ``y``) and, when written, the pad read
            back with ``custom_spokes``.
        """
        if isinstance(spokes, str):
            spokes = [s for s in re.split(r"[,\s]+", spokes) if s]
        if not spokes:
            return {"ok": False, "reason": "spokes is required"}
        frame = frame.strip().lower()
        params = _relief_target(designator, pad, x, y, kind, layer, footprint)
        read = await get_bridge().send_command_async(
            "pcb.pad_relief", dict(params, action="read"))
        if not isinstance(read, dict):
            return read
        try:
            planned = pad_relief.resolve(read, list(spokes), frame, width)
        except pad_relief.SpokeError as exc:
            return {"ok": False, "reason": str(exc), "outline": read.get("outline")}
        if dry_run:
            return {"ok": True, "dry_run": True, "planned": planned, "pad": read}
        params["action"] = "spokes"
        params["points"] = pad_relief.points(planned)
        if width is not None:
            params["width"] = repr(float(width))
        if gap is not None:
            params["gap"] = repr(float(gap))
        reply = await get_bridge().send_command_async("pcb.pad_relief", params)
        if isinstance(reply, dict):
            reply["planned"] = planned
        return reply

    async def _board_regions(params: dict[str, Any]) -> dict[str, Any]:
        return await get_bridge().send_command_async("pcb.board_regions", params)

    def _points(x1: float, y1: float, x2: float, y2: float) -> dict[str, str]:
        return {"x1": repr(float(x1)), "y1": repr(float(y1)),
                "x2": repr(float(x2)), "y2": repr(float(y2))}

    @mcp.tool()
    async def pcb_get_board_regions() -> dict[str, Any]:
        """Read the active board's rigid-flex setup: its board regions
        (index, name, layer stack, 3D lock and bend lines), the split
        lines that divide it, and the layer stacks with their copper
        layers and whether each is flex.

        Returns:
            ``regions`` (each with its ``bend_lines``: ``from``, ``to``
            in mils, ``radius_mils``, ``angle``, ``fold_index``),
            ``split_lines`` (by index) and ``layer_stacks``. A region is
            named in the other tools by its name or by "#<index>".
            ``rigid_flex_advanced`` is true on a board in Advanced
            rigid-flex mode: there the board keeps all bend lines in one
            list, each region lists the ones whose middle lies in it
            (``outline_index`` is the place in the board's list), and
            ``unplaced_bend_lines`` holds those whose middle is in no
            region, named "#unplaced" in the bend line tools.
        """
        return await _board_regions({"action": "read"})

    @mcp.tool()
    async def pcb_split_board(x1: float, y1: float, x2: float, y2: float) -> dict[str, Any]:
        """Divide the board into layer stack regions along a split line
        from (x1, y1) to (x2, y2), in mils from the board origin, as
        Board Planning Mode's Define Split Line does. Draw it across the
        board, past the outline at both ends.

        Both halves may come back with the same name: tell them apart by
        index and give each its own (pcb_set_board_region), then a layer
        stack (pcb_layer_stacks assign).

        Returns:
            The rigid-flex setup afterwards, with ``changed`` true when a
            split line was added. Rebuilding the regions empties an
            Advanced-mode board's bend lines; they are put back, and
            ``bend_lines_not_restored`` counts any that could not be.
        """
        return await _board_regions({"action": "split", **_points(x1, y1, x2, y2)})

    @mcp.tool()
    async def pcb_remove_split_line(index: int) -> dict[str, Any]:
        """Remove a split line (its index from pcb_get_board_regions); the
        regions on either side join again. Bend lines are kept as in
        pcb_split_board.
        """
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        return await _board_regions({"action": "unsplit", "index": str(index)})

    @mcp.tool()
    async def pcb_add_bend_line(
        region: str,
        x1: float, y1: float, x2: float, y2: float,
        radius_mils: float, angle: float, fold_index: int = 0,
    ) -> dict[str, Any]:
        """Add a bend line across a flex board region, from (x1, y1) to
        (x2, y2) in mils from the board origin, with its bend radius, bend
        angle in degrees and fold order (the order bends are folded in 3D).
        The region is named as pcb_get_board_regions lists it, or
        "#<index>". Altium stretches the line to the region's edges; a
        line that does not cross the region is refused. In Advanced
        rigid-flex mode the line is kept as drawn and is refused when its
        middle is not in the region.

        Returns:
            The rigid-flex setup afterwards, the new line in
            ``bend_lines``.
        """
        if radius_mils < 0:
            return {"ok": False, "reason": "radius_mils is 0 or more"}
        if not -360 <= angle <= 360:
            return {"ok": False, "reason": "angle is from -360 to 360 degrees"}
        if fold_index < 0:
            return {"ok": False, "reason": "fold_index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        return await _board_regions({
            "action": "add_bend", "region": region.strip(), **_points(x1, y1, x2, y2),
            "radius_mils": repr(float(radius_mils)), "angle": repr(float(angle)),
            "fold_index": str(fold_index)})

    @mcp.tool()
    async def pcb_modify_bend_line(
        region: str,
        index: int,
        radius_mils: Optional[float] = None,
        angle: Optional[float] = None,
        fold_index: Optional[int] = None,
    ) -> dict[str, Any]:
        """Change a bend line's radius, angle or fold order: the region it
        belongs to and its index there, as pcb_get_board_regions lists
        them ("#unplaced" for a line in ``unplaced_bend_lines``). Read
        back in the region's ``bend_lines``.
        """
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        params: dict[str, Any] = {"action": "modify_bend", "region": region.strip(),
                                  "index": str(index)}
        if radius_mils is not None:
            if radius_mils < 0:
                return {"ok": False, "reason": "radius_mils is 0 or more"}
            params["radius_mils"] = repr(float(radius_mils))
        if angle is not None:
            if not -360 <= angle <= 360:
                return {"ok": False, "reason": "angle is from -360 to 360 degrees"}
            params["angle"] = repr(float(angle))
        if fold_index is not None:
            if fold_index < 0:
                return {"ok": False, "reason": "fold_index is 0 or more"}
            params["fold_index"] = str(fold_index)
        if len(params) == 3:
            return {"ok": False, "reason": "give radius_mils, angle or fold_index"}
        return await _board_regions(params)

    @mcp.tool()
    async def pcb_delete_bend_line(region: str, index: int) -> dict[str, Any]:
        """Delete a bend line: the region it belongs to and its index there,
        as pcb_get_board_regions lists them ("#unplaced" for a line in
        ``unplaced_bend_lines``)."""
        if index < 0:
            return {"ok": False, "reason": "index is 0 or more"}
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        return await _board_regions({"action": "delete_bend", "region": region.strip(),
                                     "index": str(index)})

    @mcp.tool()
    async def pcb_set_board_region(
        region: str,
        name: str = "",
        locked_3d: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Rename a board region, or lock it in 3D (folding the board then
        moves the other regions around it) or unlock it.

        Args:
            region: The region, by name or "#<index>" (pcb_get_board_regions).
            name: Its new name.
            locked_3d: Lock (True) or unlock (False).
        """
        if not region.strip():
            return {"ok": False, "reason": "region is required"}
        if not name.strip() and locked_3d is None:
            return {"ok": False, "reason": "give name or locked_3d"}
        reply: dict[str, Any] = {}
        if name.strip():
            reply = await _board_regions({"action": "rename", "region": region.strip(),
                                          "name": name.strip()})
            if not (isinstance(reply, dict) and "regions" in reply):
                return reply
            region = name.strip()
        if locked_3d is not None:
            reply = await _board_regions({"action": "lock_3d", "region": region.strip(),
                                          "locked": "true" if locked_3d else "false"})
        return reply

    @mcp.tool()
    async def pcb_layer_stacks(
        action: str = "list",
        stack: str = "",
        name: str = "",
        flex: Optional[bool] = None,
        layer: str = "",
        region: str = "",
    ) -> dict[str, Any]:
        """List or change the board's layer stacks for rigid-flex: each
        region uses one stack, and a flex region a stack with fewer
        copper layers.

        Args:
            action: list, create (name, flex), rename (stack, name),
                remove (stack), set_flex (stack, flex), enable_layer /
                disable_layer (stack, layer: a copper layer of the board),
                or assign (stack, region: give a board region this stack).
            stack: The stack to act on, by name.
            name: The new stack's name, or the new name.
            flex: Whether the stack is flex.
            layer: A copper layer name, e.g. "Top Layer".
            region: A board region's name.

        Returns:
            The rigid-flex setup afterwards (see pcb_get_board_regions).
        """
        action = action.strip().lower()
        needs = {"list": (), "create": (), "rename": ("stack", "name"),
                 "remove": ("stack",), "set_flex": ("stack", "flex"),
                 "enable_layer": ("stack", "layer"),
                 "disable_layer": ("stack", "layer"),
                 "assign": ("stack", "region")}
        if action not in needs:
            return {"ok": False, "reason": "action is one of " + ", ".join(needs)}
        given = {"stack": stack.strip(), "name": name.strip(),
                 "flex": "" if flex is None else ("true" if flex else "false"),
                 "layer": layer.strip(), "region": region.strip()}
        missing = [k for k in needs[action] if not given[k]]
        if missing:
            return {"ok": False, "reason": f"{action} needs " + ", ".join(missing)}
        params: dict[str, Any] = {"action": action}
        params.update({k: v for k, v in given.items() if v})
        return await get_bridge().send_command_async("pcb.layer_stacks", params)

    @mcp.tool()
    async def pcb_gloss(nets: list[str], mode: str = "gloss") -> dict[str, Any]:
        """Run Altium's Gloss (smooth and shorten the routing) or Retrace
        (re-run it at the current width and clearance rules) on the
        routing of the given nets, and report each net's track count and
        routed length before and after.

        Only these nets' tracks and arcs are touched: they are selected,
        the command runs on the selection, and the selection is cleared.
        Gloss can reshape copper routed by hand: check the result.

        Args:
            nets: Net names.
            mode: "gloss" or "retrace".

        Returns:
            ``mode``, ``selected`` and ``nets`` (``tracks_before`` /
            ``tracks_after``, ``length_before_mils`` /
            ``length_after_mils``).
        """
        items = [n.strip() for n in (nets or []) if n and n.strip()]
        if not items:
            return {"ok": False, "reason": "nets is required"}
        if any("\t" in n for n in items):
            return {"ok": False, "reason": "a net name cannot hold a tab"}
        mode = mode.strip().lower()
        if mode not in ("gloss", "retrace"):
            return {"ok": False, "reason": "mode is gloss or retrace"}
        return await get_bridge().send_command_async(
            "pcb.gloss", {"nets": "\t".join(items), "mode": mode}, timeout=300.0)

    @mcp.tool()
    async def pcb_physical_stack(style: Optional[int] = None) -> dict[str, Any]:
        """Read the board's whole physical layer stack top down, as Altium's
        Layer Stack Manager shows it: copper, dielectric, solder mask,
        overlay and paste layers, each with its Z top, Z bottom and
        thickness in mils; a dielectric or mask layer also with its type
        (Altium's number), material, constant, loss tangent and stiffener
        flag. Also the stack style and the finished board thickness.

        Args:
            style: Set the stack style (Altium's number; read it first).

        Returns:
            ``style``, ``stacks_count``, ``total_thickness_mils`` and
            ``layers``. The layers are the master stack's; a rigid-flex
            board has one stack per kind of board region (``stacks_count``
            more than 1), each listed by pcb_layer_stack_manager.
        """
        params: dict[str, Any] = {}
        if style is not None:
            if style < 0:
                return {"ok": False, "reason": "style is 0 or more"}
            params["style"] = str(style)
        return await get_bridge().send_command_async("pcb.physical_stack", params)

    @mcp.tool()
    async def pcb_layer_stack_manager(include_model: str = "",
                                      compare: bool = True) -> dict[str, Any]:
        """Read the Layer Stack Manager's own data for the open board.

        Nothing is written.

        pcb_physical_stack reads the board's layer objects (Z, thickness,
        material, constant). This reads the Layer Stack Manager's own data,
        which holds more: each layer's type (copper, core, prepreg,
        dielectric, solder_mask, overlay or other), material, thickness, dielectric
        constant, copper weight, and every named material / process
        property that has a value, such as glass construction, resin
        content, Tg, frequency, copper weight and process, or pullback;
        the drill pairs; the stack (symmetric, flex), via spans, drill
        spans and impedance profiles. The manager's provider is dropped
        first, so the read follows the board as it is now.

        Args:
            include_model: "" for none; "xml" adds the manager's model as
                its StackupDocument XML, "records" the same as |KEY=VALUE|
                records.
            compare: Also read pcb_physical_stack and report where the
                manager disagrees with the board's own stack
                (``out_of_step``). The manager keeps its own copy of the
                stack; once it has one, a script write to the board's
                stack (pcb_set_dielectric, pcb_modify_layer, a rebuild)
                does not reach it, and the manager goes on showing, and on
                its next apply writing back, the old values.
                pcb_sync_stack_manager brings it back in step.

        A rigid-flex board has one stack per kind of board region. The
        top-level layers and spans are the first stack's; with more than one
        stack, ``stacks`` gives every stack with its own layers and spans, and
        ``branches`` which stack each section of the board uses.

        Returns:
            ``layers`` (name, guid, type_id, type, material,
            thickness_mils, dielectric_constant, weight (weight_read
            false below Altium 24, where it cannot be read), enabled,
            properties), ``property_names``, ``drill_pairs`` (the board's
            own pairs: name, start_layer / stop_layer ids and their names,
            micro_via, back_drill, stacks), ``stacks`` (name, id, flex,
            region, layers, via_spans, drill_spans), ``branches``
            (name, sections: name, parent, stacks), ``stack`` (name, id,
            symmetric, flex),
            ``stacks_count``, ``stackup_type``, ``roughness_model``,
            ``via_spans`` (name, type, start_layer, stop_layer; before
            Altium 25 ``layers_read`` false instead of the two layers),
            ``drill_spans``, ``impedance_profiles`` (name, impedance_ohm)
            and, when asked, ``model``; with compare, ``out_of_step``
            (layer, field, board, stack_manager) and ``in_step``.
        """
        model = (include_model or "").strip().lower()
        if model not in ("", "xml", "records"):
            return {"ok": False,
                    "reason": 'include_model is "", "xml" or "records"'}
        # The model holds every stack whole. A board with one stack needs
        # none of it, so it is read only when asked for or when the reply
        # counts more than one stack.
        bridge = get_bridge()
        params: dict[str, Any] = {"include_model": model} if model else {}
        result = await bridge.send_command_async("pcb.layer_stack_manager", params)
        multi = isinstance(result, dict) and int(result.get("stacks_count") or 1) > 1
        if multi and "layers" in result:
            stacks = None
            if model == "xml":
                try:
                    stacks = read_stack_model(result.get("model") or "")
                except (ValueError, SyntaxError):
                    stacks = None
            else:
                stacks, _ = await _stack_model(bridge)
            if stacks is not None:
                result["stacks"] = stacks["stacks"]
                result["branches"] = stacks["branches"]
                drill_pair_stacks(result.get("drill_pairs") or [], stacks["stacks"])
        if compare and isinstance(result, dict) and "layers" in result:
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(result, physical)
            result["out_of_step"] = diff
            result["in_step"] = not diff
        return result

    @mcp.tool()
    async def pcb_sync_stack_manager(dry_run: bool = True) -> dict[str, Any]:
        """Bring the Layer Stack Manager's own copy of the stack back in step
        with the board.

        Once a board carries the manager's copy, script writes to its stack
        (pcb_set_dielectric, pcb_modify_layer, a rebuild) do not reach it:
        the manager shows the old values and writes them back on its next
        apply, pcb_move_layer included. This writes the board's thickness,
        dielectric constant, material and core / prepreg type into the
        manager's model, loads it and applies it to the board, all through
        Altium; the board's own values do not change. A layer only one side
        has is refused: the manager's layers are added or removed in the
        Layer Stack Manager itself.

        Args:
            dry_run: Only list what would change (the default).

        The load gives every layer and impedance profile in the manager a
        new id; width and differential pair rules linked to a profile are
        linked to it again (``profile_rules``).

        Returns:
            ``in_step`` before, ``changes`` (layer, field, value) and, once
            run, ``in_step_after``, ``out_of_step_after``, ``symmetric`` and
            ``symmetric_after`` (Altium keeps a stack symmetric only when it
            is), ``rules_relinked`` and ``profile_rules`` (rule, profile,
            state: kept, relinked, failed or profile_gone). Refused:
            ``layers_differ``.
        """
        return await sync_stack_manager(get_bridge(), dry_run)

    @mcp.tool()
    async def pcb_compute_impedance(
        apply: bool = True, force: bool = False,
        modes: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Run Altium's impedance solver on the board's impedance profiles.

        The Layer Stack Manager's own field solver (its Impedance tab), run
        with no dialog. Widths and impedances set on a profile through
        pcb_impedance_profile_layer are not recalculated until it runs.

        What it solves on a line is that line's calculation mode, set in
        the Layer Stack Manager (``solves`` in the reply):
        "width": finds the trace width for the profile's target (a layer
        newly enabled on a profile starts this way); a pair keeps its gap.
        "gap": finds a pair's gap, the width kept.
        "impedance": works out the impedance of the width as it is (most
        existing lines); a width of 0 is skipped.
        ``modes`` changes that first: one entry per line, profile, layer,
        solve ("width", "gap" for a pair, "impedance") and, on a rigid-flex
        board, stack. The line must exist (the layer enabled on the
        profile); anything unclear is refused before anything is written.
        The change is loaded through the manager's model, which gives
        every id in the stack a new one; width and pair rules linked to a
        profile are linked to it again (``profile_rules``).

        With apply the results are written into the board, as the
        manager's own apply does; profile links in design rules are kept.
        The apply writes the manager's whole copy of the stack, so like
        pcb_move_layer it is refused while that copy disagrees with the
        board's stack (``out_of_step``; pcb_sync_stack_manager brings them
        in step), unless force.

        Args:
            apply: Write the solved values into the board (default).
                False only reports what the solver finds (no modes).
            force: Apply even when the Layer Stack Manager disagrees with
                the board's stack (its values are then written back).
            modes: Lines whose mode to change first, as above.

        Returns:
            ``applied``, ``solve_ms``, ``apply_ms`` and ``lines``, one per
            profile and layer: profile, stack, layer, solves, width_mils,
            gap_mils (pairs), ohms, target_ohms, error_percent,
            within_tolerance and ``changed`` (each value the solve changed,
            as [before, after]); ``lines_changed`` and
            ``outside_tolerance`` count them. With modes: ``modes_set``
            (profile, stack, layer, solve, was), ``rules_relinked`` and
            ``profile_rules``. Refused: ``out_of_step``, ``problems``.
        """
        modes = list(modes or [])
        if modes and not apply:
            return {"ok": False,
                    "reason": ("modes are written into the board's stack, and the "
                               "solve with them; they need apply")}
        bridge = get_bridge()
        manager: Any = None
        if modes:
            manager = await bridge.send_command_async(
                "pcb.layer_stack_manager", {"include_model": "records"})
            if not isinstance(manager, dict) or not manager.get("model"):
                return {"ok": False,
                        "reason": "the Layer Stack Manager's model could not be read",
                        "reply": manager}
        if apply and not force:
            if manager is None:
                manager = await bridge.send_command_async("pcb.layer_stack_manager", {})
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(manager, physical)
            if diff:
                return {"ok": False,
                        "reason": ("the Layer Stack Manager disagrees with the board's "
                                   "stack; an apply would write its values back over "
                                   "the board's. pcb_sync_stack_manager brings it in "
                                   "step (force=True applies anyway, apply=False only "
                                   "solves)"),
                        "out_of_step": diff}
        modes_set: list[dict[str, Any]] = []
        loaded: Any = None
        if modes:
            model, modes_set, problems = impedance_mode_edits(manager["model"], modes)
            if problems:
                return {"ok": False, "reason": "; ".join(problems), "problems": problems}
            if modes_set:
                loaded = await bridge.send_command_async(
                    "pcb.load_stack_manager_model", {"model": model}, timeout=120.0)
                if not isinstance(loaded, dict) or loaded.get("success") is False:
                    return loaded
        result = await bridge.send_command_async(
            "pcb.compute_impedance", {"apply": "true" if apply else "false"},
            timeout=120.0)
        if not isinstance(result, dict) or "model_after" not in result:
            return result
        try:
            report = impedance_solve_report(result.get("model_before") or "",
                                            result.get("model_after") or "")
        except (ValueError, SyntaxError) as exc:  # ET.ParseError is a SyntaxError
            return {"ok": False, "applied": result.get("applied"),
                    "reason": "the Layer Stack Manager's model did not parse: %s" % exc}
        out = {"applied": result.get("applied"), "solve_ms": result.get("solve_ms"),
               "apply_ms": result.get("apply_ms"), **report}
        if modes:
            out["modes_set"] = modes_set
            if isinstance(loaded, dict):
                out["rules_relinked"] = loaded.get("rules_relinked")
                out["profile_rules"] = loaded.get("profile_rules")
                out["symmetric_after"] = loaded.get("symmetric_after")
        return out

    @mcp.tool()
    async def pcb_make_layer_stack(
        layers: list[dict[str, Any]],
        dry_run: bool = True,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make the board's layer stack match a wanted one, copper and
        dielectrics, top to bottom.

        Copper first: outer layers renamed, inner ones kept where the wanted
        stack has the same kind in the same order (a plane keeps its pour),
        the rest dropped (refused when objects lie on them), new ones added
        as plain copper. Then each gap's dielectrics are trimmed to the
        wanted count and set. A dielectric cannot be added, so a gap with
        fewer than wanted is refused: plan one per gap.

        The board must be saved first. Any failure closes it unsaved and
        reopens it, which restores it. A run that matches also brings the
        Layer Stack Manager's own copy of the stack in step
        (``stack_manager``, as pcb_sync_stack_manager reports it); save
        afterwards.

        Args:
            layers: Top to bottom: ``{"kind": "copper", "name",
                "thickness_mils", "plane": false}`` or ``{"kind":
                "dielectric", "thickness_mils", "type": "core" | "prepreg",
                "constant", "loss_tangent", "material", "name"}``.
            dry_run: Only plan (the default).
            board_path: The .PcbDoc; it is brought to the front.

        Returns:
            ``wanted``, ``copper_edits`` (and ``dielectric_edits`` once run),
            ``mismatches`` (empty when the board reads as wanted), ``done``,
            ``stack_manager`` after a run that matches, and ``restored``
            after a failure.
        """
        from ..design.layer_stack_plan import (StackError, copper_round,
                                               dielectric_round, mismatches,
                                               read_wanted)
        try:
            wanted = read_wanted(layers)
        except StackError as exc:
            return {"ok": False, "reason": str(exc)}
        bridge = get_bridge()
        if board_path:
            front = await bridge.send_command_async(
                "application.set_active_document", {"file_path": board_path})
            if isinstance(front, dict) and front.get("success") is False:
                return {"ok": False, "reason": f"{board_path} could not be brought to the front",
                        "reply": front}
        doc = await bridge.send_command_async("application.get_active_document", {}) or {}
        board = str(doc.get("file_path", "")) if isinstance(doc, dict) else ""
        if not board.lower().endswith(".pcbdoc"):
            return {"ok": False, "reason": "no board is in front; give board_path"}
        on_board = {"board_path": board}

        async def rows() -> list[dict[str, Any]]:
            reply = await bridge.send_command_async("pcb.physical_stack", {})
            return (reply or {}).get("layers", []) if isinstance(reply, dict) else []

        async def copper() -> list[dict[str, Any]]:
            reply = await bridge.send_command_async("pcb.copper_layers", on_board)
            return (reply or {}).get("layers", []) if isinstance(reply, dict) else []

        try:
            first = copper_round(await rows(), wanted, await copper())
        except StackError as exc:
            return {"ok": False, "reason": str(exc)}
        result: dict[str, Any] = {"board": board, "dry_run": dry_run,
                                  "wanted": [w.describe() for w in wanted],
                                  "copper_edits": first}
        if dry_run:
            return result
        if doc.get("modified"):
            return {**result, "ok": False,
                    "reason": "save the board first; a failed run is undone by reopening it"}

        async def apply(edit: dict[str, Any]) -> Optional[Any]:
            """None when the edit held, else what Altium answered."""
            if edit["do"] == "drop":
                reply = await bridge.send_command_async(
                    "pcb.drop_stack_layer", {**on_board, "layer": edit["layer"]})
                return None if isinstance(reply, dict) and reply.get("still_there") is False \
                    else reply
            if edit["do"] == "rename":
                ask = {**on_board, "layer": edit["layer"], "rename_to": edit["to"]}
                if "thickness_mils" in edit:
                    ask["thickness_mils"] = repr(float(edit["thickness_mils"]))
                reply = await bridge.send_command_async("pcb.tune_copper_layer", ask)
                return None if isinstance(reply, dict) and reply.get("missed") == [] else reply
            if edit["do"] == "add":
                names_before = {c["name"] for c in await copper()}
                await bridge.send_command_async(
                    "pcb.add_layer", {"layer": edit["slot"], "below": edit["under"]})
                added = [c["name"] for c in await copper() if c["name"] not in names_before]
                if len(added) != 1:
                    return {"added": added}
                reply = await bridge.send_command_async("pcb.tune_copper_layer", {
                    **on_board, "layer": added[0], "rename_to": edit["name"],
                    "thickness_mils": repr(float(edit["thickness_mils"])), "plain": "true"})
                return None if isinstance(reply, dict) and reply.get("missed") == [] else reply
            ask = {"layer": edit["layer"], "rename_to": edit["to"]}
            for key in ("type", "material"):
                if key in edit:
                    ask[key] = str(edit[key])
            for key in ("thickness_mils", "constant", "loss_tangent"):
                if key in edit:
                    ask[key] = repr(float(edit[key]))
            reply = await bridge.send_command_async("pcb.set_dielectric", ask)
            return None if isinstance(reply, dict) and not reply.get("not_applied") else reply

        trouble: Optional[dict[str, Any]] = None
        for edit in first:
            answer = await apply(edit)
            if answer is not None:
                trouble = {"edit": edit, "reply": answer}
                break
        if trouble is None:
            try:
                result["dielectric_edits"] = dielectric_round(await rows(), wanted)
            except StackError as exc:
                trouble = {"edit": "dielectrics", "reply": str(exc)}
        for edit in result.get("dielectric_edits", []) if trouble is None else []:
            answer = await apply(edit)
            if answer is not None:
                trouble = {"edit": edit, "reply": answer}
                break
        result["mismatches"] = None if trouble else mismatches(await rows(), wanted)
        result["failed"] = trouble
        result["done"] = trouble is None and not result["mismatches"]
        if result["done"]:
            # The rebuild does not reach the Layer Stack Manager's own copy of
            # the layers it kept; bring that copy in step before the save.
            result["stack_manager"] = await sync_stack_manager(bridge)
        if not result["done"]:
            await bridge.send_command_async(
                "application.close_document", {"file_path": board, "discard": "true"})
            await bridge.send_command_async("generic.run_process", {
                "process": "WorkspaceManager:OpenObject",
                "params": f"ObjectKind=Document|FileName={board}"})
            result["restored"] = True
        return result

    @mcp.tool()
    async def pcb_set_dielectric(
        layer: str,
        dielectric_type: Optional[int] = None,
        material: Optional[str] = None,
        constant: Optional[float] = None,
        loss_tangent: Optional[float] = None,
        thickness_mils: Optional[float] = None,
        stiffener: Optional[bool] = None,
        rename_to: Optional[str] = None,
    ) -> dict[str, Any]:
        """Set a dielectric or solder mask (coverlay) layer of the stack:
        its type (Altium's number), material, dielectric constant (Dk),
        loss tangent (Df), thickness and whether it is a stiffener. Each
        value is read back; any that did not take is in ``not_applied``.
        The Layer Stack Manager's own copy of the stack is then brought in
        step (``stack_manager``, as pcb_sync_stack_manager reports it).

        Args:
            layer: The layer's name as pcb_physical_stack lists it.
            rename_to: Its new name.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        params: dict[str, Any] = {"layer": layer.strip()}
        if dielectric_type is not None:
            if dielectric_type < 0:
                return {"ok": False, "reason": "dielectric_type is 0 or more"}
            params["type"] = str(dielectric_type)
        if material is not None:
            params["material"] = material
        for key, value, low in (("constant", constant, 1.0),
                                ("loss_tangent", loss_tangent, 0.0),
                                ("thickness_mils", thickness_mils, 0.0)):
            if value is not None:
                if value < low:
                    return {"ok": False, "reason": f"{key} is {low} or more"}
                params[key] = repr(float(value))
        if stiffener is not None:
            params["stiffener"] = "true" if stiffener else "false"
        if rename_to is not None:
            if not rename_to.strip():
                return {"ok": False, "reason": "rename_to is empty"}
            params["rename_to"] = rename_to.strip()
        if len(params) == 1:
            return {"ok": False, "reason": "nothing to set"}
        bridge = get_bridge()
        reply = await bridge.send_command_async("pcb.set_dielectric", params)
        if isinstance(reply, dict) and reply.get("success") is not False:
            # The write does not reach the Layer Stack Manager's own copy.
            reply["stack_manager"] = await sync_stack_manager(bridge)
        return reply

    @mcp.tool()
    async def pcb_impedance_profile(
        action: str,
        profile: str,
        name: str = "",
        target_ohms: Optional[float] = None,
        tolerance: Optional[float] = None,
        differential: Optional[bool] = None,
        coplanar: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Create, change or remove an impedance profile in the Layer Stack
        Manager. pcb_get_impedance_profiles reads them, with the width
        Altium's solver works out per layer; pcb_impedance_profile_layer
        sets a profile's limits on one layer.

        Args:
            action: create, set or remove.
            profile: The profile's name (the new one's, for create).
            name: A new name (set).
            target_ohms: The target impedance.
            tolerance: The tolerance, in percent.
            differential: A differential pair profile.
            coplanar: Coplanar (reference copper beside the trace).

        Returns:
            ``profiles_before``, ``profiles_after`` and ``not_applied``.
        """
        action = action.strip().lower()
        if action not in ("create", "set", "remove"):
            return {"ok": False, "reason": "action is create, set or remove"}
        if not profile.strip():
            return {"ok": False, "reason": "profile is required"}
        params: dict[str, Any] = {"action": action, "profile": profile.strip()}
        if name.strip():
            params["name"] = name.strip()
        for key, value in (("target_ohms", target_ohms), ("tolerance", tolerance)):
            if value is not None:
                if value <= 0:
                    return {"ok": False, "reason": f"{key} is more than 0"}
                params[key] = repr(float(value))
        for key, value in (("differential", differential), ("coplanar", coplanar)):
            if value is not None:
                params[key] = "true" if value else "false"
        return await get_bridge().send_command_async("pcb.impedance_profile", params)

    @mcp.tool()
    async def pcb_impedance_profile_layer(
        profile: str,
        layer: str,
        enabled: Optional[bool] = None,
        width_locked: Optional[bool] = None,
        gap_locked: Optional[bool] = None,
        width_mils: Optional[float] = None,
        min_width_mils: Optional[float] = None,
        max_width_mils: Optional[float] = None,
        gap_mils: Optional[float] = None,
        min_gap_mils: Optional[float] = None,
        max_gap_mils: Optional[float] = None,
        clearance_to_plane_mils: Optional[float] = None,
        use_solder_mask: Optional[bool] = None,
        mask_between_mils: Optional[float] = None,
        mask_on_top_mils: Optional[float] = None,
        top_reference: str = "",
        bottom_reference: str = "",
    ) -> dict[str, Any]:
        """Read, or set, one impedance profile's settings on one layer:
        whether it applies there, the trace width (locked, or worked out by
        Altium within its limits), the pair gap and its limits, clearance
        to plane for coplanar work, and how the solder mask over the trace
        is modelled. Every value set is read back.

        Args:
            profile: The profile's name.
            layer: The copper layer's name.
            top_reference, bottom_reference: The layers the solver takes
                as the trace's return above and below it ("none" clears
                one), as on a stack whose ground is a poured signal layer.

        A layer the profile does not hold yet is added to it
        (``layer_added``); it starts disabled with no width until Altium's
        solver runs in the Layer Stack Manager.

        Returns:
            The layer's settings with ``calculated_ohms`` (a maximum of
            ``null`` is no limit), and ``not_applied``.
        """
        if not profile.strip() or not layer.strip():
            return {"ok": False, "reason": "profile and layer are required"}
        params: dict[str, Any] = {"profile": profile.strip(), "layer": layer.strip()}
        for key, value in (("top_reference", top_reference),
                           ("bottom_reference", bottom_reference)):
            if value.strip():
                params[key] = value.strip()
        for key, value in (("enabled", enabled), ("width_locked", width_locked),
                           ("gap_locked", gap_locked), ("use_solder_mask", use_solder_mask)):
            if value is not None:
                params[key] = "true" if value else "false"
        for key, value in (("width_mils", width_mils), ("min_width_mils", min_width_mils),
                           ("max_width_mils", max_width_mils), ("gap_mils", gap_mils),
                           ("min_gap_mils", min_gap_mils), ("max_gap_mils", max_gap_mils),
                           ("clearance_to_plane_mils", clearance_to_plane_mils),
                           ("mask_between_mils", mask_between_mils),
                           ("mask_on_top_mils", mask_on_top_mils)):
            if value is not None:
                if value < 0:
                    return {"ok": False, "reason": f"{key} is 0 or more"}
                params[key] = repr(float(value))
        reply = await get_bridge().send_command_async("pcb.impedance_profile_layer", params)
        if isinstance(reply, dict):
            # Altium keeps "no limit" as the largest coordinate, 214748.36 mils.
            for key in ("max_width_mils", "max_gap_mils"):
                if isinstance(reply.get(key), (int, float)) and reply[key] > 200000:
                    reply[key] = None
        return reply

    @mcp.tool()
    async def pcb_via_structures(limit: int = 200) -> dict[str, Any]:
        """How the board's vias are protected and drilled: each via's
        IPC-4761 type (0 = none .. 12, named as in lib_set_via_properties)
        and its features (tenting, plugging, filling and capping, each with
        side and material; Altium's numbers) and its back drilling (stub
        lengths and hole oversize). Vias that agree are counted together.

        Args:
            limit: The most distinct kinds listed.

        Returns:
            ``vias`` and ``structures`` (``vias``, ``structure_type``,
            ``structure``, ``structure_label``, ``features``,
            ``back_drilled``, ``top_stub_mils``, ``bottom_stub_mils``,
            ``oversize_mils``).
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        return await get_bridge().send_command_async("pcb.via_structures", {"limit": str(limit)})

    @mcp.tool()
    async def pcb_pours_at(x: float, y: float) -> dict[str, Any]:
        """Which pours on the active board have a point inside their
        outline, with each pour's net and layer: is this via inside the
        GND pour, which pours overlap here.

        The outline, not the poured copper: a point in a gap of a poured
        pour still counts.

        Args:
            x: X in mils, from the board origin.
            y: Y in mils, from the board origin. ``obj_query``,
                ``pcb_get_vias`` and ``pcb_get_copper`` give ABSOLUTE
                positions: subtract the board origin first.

        Returns:
            ``pours`` (``name``, ``net``, ``layer``), ``found`` and
            ``pours_examined``.
        """
        return await get_bridge().send_command_async(
            "pcb.pours_at", {"x": repr(float(x)), "y": repr(float(y))})

    @mcp.tool()
    async def pcb_board_options(
        polygon_name_template: Optional[int] = None,
        display_unit: Optional[str] = None,
        origin_x: Optional[float] = None,
        origin_y: Optional[float] = None,
    ) -> dict[str, Any]:
        """Read, or set, settings saved in the active board: the template
        new pours are named from, (read only) whether split planes are
        made automatically, the unit Altium shows coordinates in, and
        the board's origin (Edit > Origin > Set).

        Also acts on a .PcbLib in front (its own board, never another):
        there only the display unit, the pour settings read null.

        Args:
            polygon_name_template: Altium's number for the naming
                template (read the current one first). A pour with
                AutoGenerateName set takes its name from it.
            display_unit: "mil", "mm" or "toggle" (the other one, as
                Ctrl+Q): the unit of the status bar and dialogs. Not the
                session's length unit, which length_units sets.
            origin_x, origin_y: Where the origin goes, as an ABSOLUTE
                position (from the workspace's own corner, not from the
                origin as it is now); both or neither. No object moves.
                Altium shows coordinates from it. Most tools here take
                and return absolute positions and do not follow it
                (pcb_place_via, obj_query); the few whose text says
                "from the board origin" do. Boards only.

        Returns:
            ``polygon_name_template``, ``automatic_split_planes``,
            ``display_unit`` ("mil" or "mm"), ``display_unit_raw``
            (Altium's number: 0 mm, 1 mil), ``origin_x``, ``origin_y``
            (absolute; null on a library), ``changed`` and ``not_applied``.
        """
        params: dict[str, Any] = {}
        if polygon_name_template is not None:
            if polygon_name_template < 0:
                return {"ok": False, "reason": "polygon_name_template is 0 or more"}
            params["polygon_name_template"] = str(polygon_name_template)
        if display_unit is not None:
            unit = display_unit.strip().lower() if isinstance(display_unit, str) else ""
            if unit not in _DISPLAY_UNITS:
                return {"ok": False, "reason": "display_unit is mil, mm or toggle"}
            params["display_unit"] = unit
        if origin_x is not None or origin_y is not None:
            pair = (origin_x, origin_y)
            if any(v is None or isinstance(v, bool) or not isinstance(v, (int, float))
                   or v != v or v in (float("inf"), float("-inf")) for v in pair):
                return {"ok": False, "reason": "origin_x and origin_y are given "
                        "together, each a number"}
            params["origin_x"] = repr(float(origin_x))
            params["origin_y"] = repr(float(origin_y))
        return await get_bridge().send_command_async("pcb.board_options", params)

    @mcp.tool()
    async def pcb_gerber_options(
        units: Optional[int] = None,
        decimals: Optional[int] = None,
        sort_output: Optional[bool] = None,
        software_arcs: Optional[bool] = None,
        centre_on_film: Optional[bool] = None,
        embed_apertures: Optional[bool] = None,
        panelize: Optional[bool] = None,
        g54: Optional[bool] = None,
        relief_shapes_allowed: Optional[bool] = None,
        flash_pads_only: Optional[bool] = None,
        flash_all_fills: Optional[bool] = None,
        plus_tolerance_mils: Optional[float] = None,
        minus_tolerance_mils: Optional[float] = None,
        film_x_mils: Optional[float] = None,
        film_y_mils: Optional[float] = None,
        border_mils: Optional[float] = None,
        max_aperture_mils: Optional[float] = None,
    ) -> dict[str, Any]:
        """Read, or set, the Gerber setup saved in the active board: the
        units and decimals, apertures, flashing, film size and border.

        Call with nothing to read; every option set is read back.
        proj_generate_fab_package writes the files.

        Args:
            units: Altium's number for the Gerber units (read it first).
            decimals: Altium's number for the coordinate format.
            sort_output: Sort the plot output.
            software_arcs: Write arcs as short straight segments.
            centre_on_film: Centre the plots on the film.
            embed_apertures: Write the apertures into each file (RS-274X).
            panelize: Plot the panel's layers.
            g54: Write G54 before each aperture change.
            relief_shapes_allowed: Allow relief apertures.
            flash_pads_only: Flash pad shapes only.
            flash_all_fills: Flash every fill.
            plus_tolerance_mils / minus_tolerance_mils: Aperture match
                tolerances.
            film_x_mils / film_y_mils: Film size.
            border_mils: Border around the plot.
            max_aperture_mils: Largest aperture.

        Returns:
            ``board``, ``options`` (by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {"units": units, "decimals": decimals, "sort_output": sort_output,
                  "software_arcs": software_arcs, "centre_on_film": centre_on_film,
                  "embed_apertures": embed_apertures, "panelize": panelize, "g54": g54,
                  "relief_shapes_allowed": relief_shapes_allowed,
                  "flash_pads_only": flash_pads_only, "flash_all_fills": flash_all_fills,
                  "plus_tolerance_mils": plus_tolerance_mils,
                  "minus_tolerance_mils": minus_tolerance_mils,
                  "film_x_mils": film_x_mils, "film_y_mils": film_y_mils,
                  "border_mils": border_mils, "max_aperture_mils": max_aperture_mils}
        for key, value in values.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                if value < 0:
                    return {"ok": False, "reason": f"{key} is 0 or more"}
                if key.endswith("_mils"):
                    values[key] = float(value)
        return await run_options("pcb.output_options", _GERBER_OPTIONS, values,
                                 {"group": "gerber"})

    @mcp.tool()
    async def pcb_print_options(
        scale: Optional[float] = None,
        scale_to_fit_page: Optional[bool] = None,
        x_correction: Optional[float] = None,
        y_correction: Optional[float] = None,
        show_holes: Optional[bool] = None,
        printer_fonts: Optional[bool] = None,
        software_arcs: Optional[bool] = None,
        pad_nets: Optional[bool] = None,
        pad_numbers: Optional[bool] = None,
        border_mils: Optional[float] = None,
        composite_type: Optional[int] = None,
        batch_type: Optional[int] = None,
    ) -> dict[str, Any]:
        """Read, or set, the print setup saved in the active board:
        scale, fit to page, corrections, holes and pad labels.

        Call with nothing to read; every option set is read back.
        proj_export_pdf prints.

        Args:
            scale: Print scale (1 is full size).
            scale_to_fit_page: Fit the board to the page instead.
            x_correction / y_correction: Scale corrections for the
                printer (1 is none).
            show_holes: Draw the holes.
            printer_fonts: Print text with the printer's fonts.
            software_arcs: Draw arcs as short straight segments.
            pad_nets: Print net names on pads.
            pad_numbers: Print pad numbers.
            border_mils: Border around the print.
            composite_type / batch_type: Altium's numbers for how layers
                are combined and split into pages (read them first).

        Returns:
            ``board``, ``options`` (by these names), ``changed``,
            ``not_applied``, ``refused`` and ``unknown``.
        """
        values = {"scale": scale, "scale_to_fit_page": scale_to_fit_page,
                  "x_correction": x_correction, "y_correction": y_correction,
                  "show_holes": show_holes, "printer_fonts": printer_fonts,
                  "software_arcs": software_arcs, "pad_nets": pad_nets,
                  "pad_numbers": pad_numbers, "border_mils": border_mils,
                  "composite_type": composite_type, "batch_type": batch_type}
        for key in ("scale", "x_correction", "y_correction"):
            if values[key] is not None:
                if values[key] <= 0:
                    return {"ok": False, "reason": f"{key} is more than 0"}
                values[key] = float(values[key])
        for key in ("border_mils", "composite_type", "batch_type"):
            if values[key] is not None and values[key] < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        if border_mils is not None:
            values["border_mils"] = float(border_mils)
        return await run_options("pcb.output_options", _PRINT_OPTIONS, values,
                                 {"group": "print"})

    @mcp.tool()
    async def pcb_export_component_model(
        designator: str,
        out_path: str,
    ) -> dict[str, Any]:
        """Write one placed part's 3D model, as it sits on the board, to
        a STEP file. No dialog.

        proj_export_step writes the whole board; lib_export_3d_model
        writes a model from a library footprint.

        Args:
            designator: The part, e.g. "U1".
            out_path: Full path of the .step file to write.

        Returns:
            ``saved`` (what Altium answered) and ``written`` (a file is
            at out_path that was not there before, or is newer).
        """
        import os
        if not designator.strip():
            return {"ok": False, "reason": "designator is required"}
        if not out_path or not os.path.isabs(out_path):
            return {"ok": False, "reason": "out_path must be a full path"}
        if os.path.splitext(out_path)[1].lower() not in (".step", ".stp"):
            return {"ok": False, "reason": "out_path is a .step or .stp file"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        before = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
        reply = await get_bridge().send_command_async(
            "pcb.export_component_model",
            {"designator": designator.strip(), "out_path": out_path},
            timeout=120.0)
        if isinstance(reply, dict) and "saved" in reply:
            after = os.path.getmtime(out_path) if os.path.isfile(out_path) else None
            reply["written"] = after is not None and after != before
        return reply

    @mcp.tool()
    async def pcb_get_design_rules() -> dict[str, Any]:
        """Get all design rules from the active PCB.

        Every rule kind. ``rule_kind`` is a raw enum ordinal that differs
        between builds; read ``descriptor``, which names the kind and its
        values. Clearance-family rules also carry ``gap_mm``; trust it
        over the descriptor for Board Outline Clearance, whose descriptor
        always says ``Gap=0mil``. That rule's per-object table cannot be
        read. ``from_schematic``
        is true for a rule defined by a directive or parameter on the
        schematic: the next update from the schematic rewrites it, so
        change it there.

        Returns:
            Dictionary with "rules" array (each with name, rule_kind,
            enabled, priority, scope_1, scope_2, comment, descriptor,
            from_schematic, and
            gap_mm for clearance, component, hole-to-hole and board
            outline clearance rules, and net_scope for clearance rules:
            different_nets, same_net or any_net) and "count".
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_design_rules", {})
        return result

    @mcp.tool()
    async def pcb_drc_rules(action: str = "show", note: str = "") -> dict[str, Any]:
        """The design rules a DRC checks against, and the approved set.

        A DRC passes under whatever rules the board holds, so the rules
        themselves are approved: the approved sheet is kept beside the
        board (<board>.DrcRules.json), and every DRC compares against it
        and names each rule added, removed, loosened, re-scoped or switched
        off since. Rule edits made through the tools are logged beside it
        (<board>.DrcRules.log.jsonl).

        Args:
            action: "show" (the rule sheet, its fingerprint and its
                difference from the approved set), "changes" (only the
                difference and the logged edits), or "approve" (keep the
                current rules as the approved set). Approve only when the
                user has read the sheet and said to approve it; never to
                make a DRC pass.
            note: Kept with an approval: who approved it and why.

        Returns:
            ``board_path``, ``fingerprint``, ``approved`` with
            ``approved_at``, ``changes_since_approval`` (each with
            ``loosened``: true lets more through, null needs review),
            ``logged_changes``, and for show the ``sheet``.
            ``not_recorded_at_approval``: fields only one of the two sheets
            has, so a change in them is not seen; approve it again.
        """
        from ..export import drc_rules

        action = (action or "show").strip().lower()
        if action not in ("show", "changes", "approve"):
            return {"ok": False, "reason": "action is show, changes or approve"}
        got = await get_bridge().send_command_async("pcb.get_design_rules", {})
        if not isinstance(got, dict) or not isinstance(got.get("rules"), list):
            return {"ok": False, "reason": "the board's rules could not be read", "reply": got}
        rules, board = got["rules"], str(got.get("board_path") or "")
        if not board:
            return {"ok": False, "reason": "the board has no file path; save it first"}
        if action == "approve":
            done = drc_rules.write_baseline(board, rules, note=note)
            return {"ok": True, "approved": True, "board_path": board, **done}
        baseline = drc_rules.read_baseline(board)
        out: dict[str, Any] = {
            "ok": True, "board_path": board, "count": len(rules),
            "fingerprint": drc_rules.fingerprint(rules),
            "approved": baseline is not None,
        }
        if baseline:
            out["approved_at"] = baseline.get("approved_at")
            out["approved_note"] = baseline.get("note", "")
            out["changes_since_approval"] = drc_rules.diff(baseline["rules"], rules)
            unsaid = drc_rules.not_recorded(baseline["rules"], rules)
            if unsaid:
                out["not_recorded_at_approval"] = unsaid
            out["logged_changes"] = drc_rules.read_log(
                board, since=str(baseline.get("approved_at") or ""))
        else:
            out["logged_changes"] = drc_rules.read_log(board)
            out["note"] = ("no approved rule set yet: show the sheet to the user, "
                           "and approve it once they have")
        if action == "show":
            out["sheet"] = drc_rules.sheet(rules)
        return out

    @mcp.tool()
    async def pcb_set_rules_enabled(
        names: list[str],
        enabled: bool,
        match: str = "name",
    ) -> dict[str, Any]:
        """Bulk-toggle the DRC-enabled flag on design rules by name.

        For example, silence Silk-to-Silk while sweeping Clearance. It
        flips ``DRCEnabled`` (whether DRC checks the rule), not
        ``Enabled``.

        Args:
            names: Rule names to toggle. With ``match="name"`` (default)
                each entry is matched case-insensitively against
                ``Rule.Name``; a trailing ``*`` wildcards the suffix
                (``"Clearance*"``). With ``match="kind"`` each entry is
                a TRuleKind ordinal as a string (look up via
                ``pcb_get_design_rules``).
            enabled: New value for ``DRCEnabled``. True turns the rule
                ON in DRC; False disables it for this run.
            match: ``"name"`` (default) or ``"kind"``.

        Returns:
            Dict with:
              - ``matched``: rules that matched any pattern
              - ``updated``: how many actually changed value
              - ``enabled``: the requested target value (for confirmation)
              - ``items``: per-matched ``{name, kind, prev_enabled, new_enabled}``
        """
        if not names:
            return {"ok": False, "reason": "names list is empty"}
        # The list rides a pipe-separated field, and this tool MUTATES
        # rule state: 'A|B' would arrive as two patterns, and with the
        # trailing-* wildcard a fragment can plausibly match real rules.
        # Refuse rather than strip: stripping produces a different
        # valid pattern.
        bad = [n for n in names if "|" in str(n)]
        if bad:
            return {"ok": False, "reason":
                    f"rule names {bad} contain '|', which is the "
                    "wire-format separator; fragments could match other "
                    "rules, so the call is refused"}
        params = {
            "names": "|".join(str(n) for n in names),
            "enabled": "true" if enabled else "false",
            "match": match,
        }
        return await _rule_edit("pcb_set_rules_enabled", params,
                                "pcb.set_rules_enabled", params)

    @mcp.tool()
    async def pcb_get_clearance_violations(
        net: str = "",
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Read the violations ALREADY on the board, optionally filtered
        to one net. Does NOT run DRC.

        Reads the violation records the last DRC left; opens no dialog.
        ``violation_count: 0`` means none are STORED, not that the board
        passes: with no DRC run this session it is 0 either way (see
        ``note``). ``pcb_run_drc`` runs a fresh check, with no dialog.

        Each violation has ``x_mils``, ``y_mils``, ``layer`` and
        ``primitive1`` / ``primitive2`` ``{detail, type, net, layer,
        x_mils, y_mils}``.

        Args:
            net: Keeps a violation when either primitive is on this net
                (whole name, any case) or its description or name
                contains the text. Empty returns all.
            offset: How many matching violations to skip, for paging.
            limit: How many to return, 200 by default.

        Returns:
            ``violation_count`` (all matches), ``offset``, ``limit``,
            ``returned``, ``has_more`` (page on by ``returned``),
            ``drc_triggered``, ``note``, ``violations``. With ``net``,
            also ``violations_stored``: how many the board holds in all.
        """
        bridge = get_bridge()
        net = net.strip()
        if net:
            return await _violations_on_net(bridge, net, max(0, int(offset)),
                                            max(1, int(limit)))
        params: dict[str, Any] = {}
        if offset:
            params["offset"] = max(0, int(offset))
        if limit != 200:
            params["limit"] = max(1, int(limit))
        return await bridge.send_command_async(
            "pcb.get_clearance_violations", params, timeout=90.0)

    @mcp.tool()
    async def pcb_compare_drc_reports(before: str, after: str, offset: int = 0,
                                      limit: int = 50) -> dict[str, Any]:
        """Compare two complete Altium batch HTML reports, including repeated violations.

        Use the two report_path values returned by pcb_run_drc in chronological
        order. Compare all rows before paging changes with offset and limit.
        Read warnings, complete and same_rules before interpreting counts.
        A changed unrouted pair can be a new choice of endpoints. Inspect
        suspected additions. Use obj_zoom(action="point") on the reported
        coordinates with the matching board focused.
        """
        import asyncio
        from ..export.drc_diff import compare_reports

        try:
            return await asyncio.to_thread(compare_reports, before, after, offset=offset, limit=limit)
        except (ValueError, OSError) as exc:
            return {"ok": False, "complete": False, "reason": str(exc)}

    @mcp.tool()
    async def pcb_check_window(
        expect_file: str,
        bounds: list[float],
        clearance: float,
        min_width: float,
        nets: Optional[list[str]] = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Screen a PCB window for shorts, clearance, width and possible loose ends.

        Give the full path of the focused PCB, absolute bounds [xmin, ymin,
        xmax, ymax], and explicit clearance and min_width in session units.
        Optional nets narrow targets, keeping other copper as obstacles.
        Keep the board unchanged during the call. Limit caps returned findings.
        This is not a DRC: it does not evaluate Altium's rules or prove
        connectivity. Check limitations and unsupported shapes.
        Use pcb_run_drc for Altium's own check.
        """
        from ..layout.window_check import check_window

        try:
            return await check_window(get_bridge(), expect_file=expect_file, bounds=bounds,
                                      clearance=clearance, min_width=min_width, nets=nets, limit=limit)
        except ValueError as exc:
            return {"ok": False, "partial": True, "reason": str(exc)}

    @mcp.tool()
    async def pcb_batch_track_widths(
        expect_file: str,
        changes: list[dict[str, Any]],
        apply: bool = False,
        repour_names: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Preview or apply exact width edits to free tracks on one focused PCB.

        Give the full path and original track rows from pcb_read_geometry,
        each with new_width in session units. Keep v unchanged as five raw
        Altium integers [x1, y1, x2, y2, old width]. Exact layer and net
        names are required. The default preview writes no board data.
        With apply=true, a fresh preflight and backup precede a second
        native check and one edit group. A missing, locked, duplicate or
        stale target blocks the batch. A runtime failure may leave partial
        changes. Check stage and counters before any retry.
        Supply repour_names to rebuild named polygons before fresh readback.
        Otherwise review repour_pending. Run full DRC separately. The source
        document is left open without saving.
        """
        from ..layout.track_batch import batch_widths

        try:
            return await batch_widths(get_bridge(), expect_file, changes, apply=apply,
                                      repour_names=repour_names)
        except (ValueError, OSError) as exc:
            return {"ok": False, "reason": str(exc)}

    @mcp.tool()
    async def pcb_run_drc(allow_modal: bool = False,
                          detail: str = "full", expect_file: str = "") -> dict[str, Any]:
        """Run Design Rule Check on the active PCB, with no dialog.

        Altium's batch check of the rules ticked for batch checking, and
        the violations it leaves on the board. Each batch gets its own
        report_path in the bridge workspace. Use pcb_compare_drc_reports
        with two such paths. Optional expect_file guards the focused PCB
        with its full file path in batch mode.
        ``drc_confirmed`` is true only if this run wrote its report.
        Refused with ``SHELVED_POLYGONS`` or ``MODIFIED_POLYGONS`` while a
        pour is shelved or changed since its last pour: Altium would stop
        on a dialog. Run pcb_repour_polygons first.

        Args:
            allow_modal: True runs the check through Altium's Design Rule
                Checker DIALOG instead, which blocks the bridge for every
                session until a person presses Run or Cancel. Only for
                someone at the keyboard who wants that dialog's options.
            detail: "full" (default) or "summary": no ``rules.sheet``
                (``sheet_omitted``; read it with pcb_drc_rules) and
                ``report_rules`` only with violations
                (``report_rules_checked`` counts all). Fingerprint,
                changes and verdict stay. For repeated runs.

        Returns:
            ``violation_count`` (all), ``mode`` ("batch" or "dialog"),
            ``drc_triggered``, ``drc_confirmed``, ``report_path`` and
            ``violations`` (first 100): name, description, rule, x_mils,
            y_mils, layer, and ``primitive1`` / ``primitive2`` {detail,
            type, net, layer, x_mils, y_mils} (primitive2 empty for
            single-object rules). ``reason`` when not confirmed.
            From the report Altium wrote: ``report_counts`` (warnings,
            rule_violations, waived_violations, kept apart),
            ``report_rules`` (every rule checked and its count; a rule
            not listed was not checked), ``report_rules_add_up`` and
            ``report_stopped_at_limit`` with ``report_violation_limit``
            (Altium stopped early, so the run is not complete).
            ``rules``: what the check ran under, ``sheet`` (every rule's
            values, scopes, priority, enabled and drc_enabled),
            ``fingerprint``, ``not_checked`` with why, ``not_in_batch``
            (kinds with a rule on whose Batch box is not ticked, so this
            check skipped them), pours set to ignore
            violations, and against the rules the user approved
            (pcb_drc_rules) ``changes_since_approval`` and the logged rule
            changes. ``verdict``: pass, pass_with_waivers,
            pass_under_changed_rules, pass_unapproved_rules, fail,
            incomplete, not_run; ``verdict_reason`` says why. Report the
            verdict, never only the violation count.
            ``same_net_pad_overlaps``: pads of two parts on one net that
            touch or overlap. Altium passes these and they do not change
            the verdict; ``checked`` false means they are unknown.
        """
        from ..export.drc_rules import DETAILS, enrich_drc

        detail = (detail or "full").strip().lower()
        if detail not in DETAILS:
            return {"ok": False, "reason": "detail is full or summary"}
        bridge = get_bridge()
        if expect_file and allow_modal:
            return {"ok": False, "reason": "expect_file needs the batch DRC"}
        if allow_modal:
            return await bridge.send_command_async(
                "pcb.run_drc", {"allow_modal": "true"})
        params = {}
        if expect_file:
            from pathlib import PureWindowsPath
            expected = PureWindowsPath(expect_file)
            if not expected.is_absolute() or expected.suffix.lower() != ".pcbdoc":
                return {"ok": False, "reason": "Supply the full path of the PCB"}
            params["expect_file"] = str(expected)
        result = await bridge.send_command_async("pcb.run_drc", params, timeout=300.0)
        if isinstance(result, dict):
            if expect_file and PureWindowsPath(str(result.get("board_path"))) != expected:
                return {"ok": False, "drc_confirmed": False, "reason": "Unexpected DRC board path"}
            await enrich_drc(bridge, result, detail=detail)
        return result

    @mcp.tool()
    async def pcb_get_components(body_heights: str = "max") -> dict[str, Any]:
        """Get all components from the active PCB with position and properties.

        DATASHEET DISCIPLINE: The response carries a `_datasheet_guidance`
        block. Before drawing any conclusion about a listed part's
        electrical behavior, pin function, or voltage rating, fetch its
        manufacturer datasheet (use WebSearch + WebFetch if you don't
        already have it). Library metadata here is NOT authoritative.

        Returns:
            Dictionary with "components" array (each with designator, x, y,
            rotation, layer, footprint, bbox, and bbox_no_name_comment: the
            box without the part's designator and comment) and "count", plus
            `_datasheet_guidance` + `_datasheet_parts`.

            Two heights, in mils above the part's own side of the board,
            and neither is chosen for you: ``height_mils`` is the
            footprint's Height field as entered in the library, and
            ``model_height_mils`` the tallest 3D body (STEP or extruded;
            null without one). ``height_mismatch`` is true when they
            differ; ``body_count`` says how many bodies were read and
            ``step_body_count`` how many are STEP models. Either height
            can be wrong for a given part: check the datasheet when it
            matters. ``basic_3d_models`` names the footprints placed with
            only extruded, cylinder or sphere bodies when the Config tab
            does not allow basic 3D models: tell the user and ask before
            replacing any.

        Args:
            body_heights: ``max`` (default) gives the tallest body per
                part; ``all`` adds ``bodies``: identifier, kind (step,
                extruded, cylinder, sphere), layer, standoff_mils,
                overall_mils.
        """
        mode = (body_heights or "max").strip().lower()
        if mode not in ("max", "all"):
            return {"ok": False,
                    "reason": f"body_heights must be 'max' or 'all', got {body_heights!r}"}
        from ..preferences import basic_3d_models_report, is_basic_3d_model
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_components", {"body_heights": mode})
        if isinstance(result, dict):
            basic: dict[str, list[str]] = {}
            for comp in result.get("components") or []:
                if ("step_body_count" in comp and is_basic_3d_model(
                        int(comp.get("body_count") or 0),
                        int(comp.get("step_body_count") or 0))):
                    basic.setdefault(str(comp.get("footprint") or ""), []).append(
                        str(comp.get("designator") or ""))
            report = basic_3d_models_report(list(basic))
            if report:
                report["basic_3d_models"]["parts"] = {
                    fp: sorted(des) for fp, des in sorted(basic.items()) if fp}
                result.update(report)
        return tag_response(result, components=result, context="pcb_get_components")

    @mcp.tool()
    async def pcb_move_components(
        moves: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Move and/or rotate MANY PCB components in ONE IPC round-trip.

        One Altium transaction for the whole list.

        Args:
            moves: List of move dicts. Each dict supports:
                designator (required) , target component
                x        (optional)   , new X in the session's unit
                y        (optional)   , new Y in the session's unit
                rotation (optional)   , new rotation in degrees

            Example:
                [
                  {"designator": "U1", "x": 5000, "y": 5000, "rotation": 0},
                  {"designator": "R1", "x": 5200, "y": 4800},
                  {"designator": "C1", "rotation": 90},
                ]

        Returns:
            ``moves_applied`` and ``failed`` counts, and ``skipped``: the
            moves without a designator or anything to change, by their
            place in the list.
        """
        # Pack each move as comma-separated fields: designator,x,y,rotation
        # (empty field = leave that property unchanged). Moves joined by '|'.
        # This format is unambiguous and matches PCB_PlaceTracks.
        unread = unread_keys(moves, _MOVE_KEYS, "moves")
        if unread:
            return {"error": "UNREAD_KEYS", "reason": unread, "moves_applied": 0}
        ops: list[str] = []
        skipped: list[int] = []
        for i, m in enumerate(moves):
            desig = str(m.get("designator", "")).strip()
            if not desig:
                skipped.append(i)
                continue
            # Moves are comma-packed then pipe-joined, and this MOVES
            # components: a designator carrying either delimiter would
            # re-shape into a different move whose fragment can match a
            # real part. Refuse rather than strip ('R|1' stripped is
            # 'R1', a real component).
            if "," in desig or "|" in desig:
                return {"ok": False, "reason":
                        f"designator {desig!r} contains ',' or '|', "
                        "which are the wire-format separators; a "
                        "fragment could move another component, so the "
                        "call is refused", "moves_applied": 0}
            x_str = (
                _mils(m["x"]) if "x" in m and m["x"] is not None else ""
            )
            y_str = (
                _mils(m["y"]) if "y" in m and m["y"] is not None else ""
            )
            rot_str = (
                str(m["rotation"])
                if "rotation" in m and m["rotation"] is not None
                else ""
            )
            if x_str == "" and y_str == "" and rot_str == "":
                skipped.append(i)
                continue
            ops.append(f"{desig},{x_str},{y_str},{rot_str}")

        if not ops:
            return {"error": "No valid moves provided", "moves_applied": 0,
                    "skipped": skipped}

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.batch_move_components",
            {"moves": "|".join(ops)},
        )
        if skipped and isinstance(result, dict):
            result["skipped"] = skipped
        return result

    @mcp.tool()
    async def pcb_place_ring(
        designators: list[str],
        center_x: float,
        center_y: float,
        radius: float,
        start_angle: float = 90.0,
        clockwise: bool = True,
        span: float = 360.0,
        rotation: Optional[float] = None,
        rotation_offset: float = 0.0,
        side: str = "",
    ) -> dict[str, Any]:
        """Place parts evenly round a circle (or an arc of one), in order.

        For rings of LEDs, buttons or mounting features: the first part at
        ``start_angle`` (degrees, 0 = +X, 90 = +Y), the rest every
        ``span / n`` degrees (``span / (n - 1)`` for an arc short of a full
        turn, so both ends are used), clockwise by default. Each part
        faces the centre the same way (its rotation follows its angle plus
        ``rotation_offset``), unless ``rotation`` fixes one rotation for
        all. Placed with the exact batch placement of pcb_move_components
        (side, then turn, then origin) and read back.

        Args:
            designators: the parts, in ring order.
            center_x, center_y: the circle's centre, mils.
            radius: mils.
            start_angle: the first part's angle, degrees.
            clockwise: direction round the ring.
            span: degrees covered (360 for a full ring).
            rotation: one rotation for every part, instead of following
                the ring.
            rotation_offset: added to each part's angle when following
                the ring (0 turns a part's +X outward).
            side: "top" or "bottom" for every part; empty keeps each.

        Returns:
            The batch placement reply, plus ``positions`` [{designator, x,
            y, rotation}] as sent.
        """
        import math

        refs = [str(d).strip() for d in designators if str(d).strip()]
        if not refs:
            return {"error": "no designators", "applied": 0}
        n = len(refs)
        full = abs(span) >= 360.0 - 1e-9
        step = span / n if full or n == 1 else span / (n - 1)
        sign = -1.0 if clockwise else 1.0
        positions = []
        for k, ref in enumerate(refs):
            a = start_angle + sign * step * k
            x = center_x + radius * math.cos(math.radians(a))
            y = center_y + radius * math.sin(math.radians(a))
            rot = rotation if rotation is not None else (a + rotation_offset)
            positions.append({"designator": ref, "x": round(x, 3), "y": round(y, 3),
                              "rotation": round(rot % 360.0, 3)})
        ops = []
        layer = {"top": "TopLayer", "bottom": "BottomLayer"}.get(side.strip().lower(), "")
        for p in positions:
            ops.append(f"{p['designator']},{round(p['x'])},{round(p['y'])},"
                       f"{p['rotation']:g},{layer}")
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.import_placement", {"placements": "|".join(ops)})
        if isinstance(result, dict):
            result["positions"] = positions
        return result

    @mcp.tool()
    async def pcb_import_placement(
        placements: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Position components from a coordinate list (pick-and-place import).

        The inverse of `pcb_export_coordinates`. Each entry repositions a
        component already on the board, by designator. Absolute coordinates in
        mils, rotation in degrees; supplying `side`/`layer` flips the component
        to that side (a part already there is left alone).

        Applied in the order that gives an exact result: the side first, then
        the rotation, then the move. ``rotation`` is the FINAL rotation as
        Altium shows it, after any flip, and x/y are the component origin
        exactly, whatever the flip and the turn did to it (both move an
        asymmetric part). A part given only a side or a rotation keeps its
        origin. Every part is read back.

        A flip mirrors the part left-right (seen from the top) about its
        origin, and Altium changes the rotation it reports: a part facing
        +Y in its library faces +Y on either side at the same rotation,
        one facing +X faces -X on the bottom. For a connector, read the
        pads back (pcb_get_component_pads) to confirm which way it faces.

        Args:
            placements: list of dicts, each supporting:
                designator (required)
                x        (optional) , X in mils
                y        (optional) , Y in mils
                rotation (optional) , degrees
                side     (optional) , "top" or "bottom" (or the layer's name);
                         any other word is refused
                layer    (optional) , "TopLayer" / "BottomLayer" (overrides side)

        Returns:
            ``applied``, ``failed``, ``unknown_layers``, and ``mismatched``
            with ``mismatches`` (the first 20: designator, what is wrong,
            and the read-back x, y, rotation and layer). ``skipped``:
            the entries with no designator, by their place in the list.
        """
        unread = unread_keys(placements, _IMPORT_KEYS, "placements")
        if unread:
            return {"error": "UNREAD_KEYS", "reason": unread, "applied": 0}
        ops: list[str] = []
        skipped: list[int] = []
        for i, p in enumerate(placements):
            desig = str(p.get("designator", "")).strip()
            if not desig:
                skipped.append(i)
                continue
            x_str = _mils(p["x"]) if p.get("x") is not None else ""
            y_str = _mils(p["y"]) if p.get("y") is not None else ""
            rot_str = str(p["rotation"]) if p.get("rotation") is not None else ""
            layer = p.get("layer")
            if not layer and str(p.get("side") or "").strip():
                side = str(p["side"]).strip().lower()
                layer = _PLACEMENT_SIDES.get(re.sub(r"[\s_-]|(layer|side)$", "", side))
                if layer is None:
                    return {"error": f"side {p['side']!r} of {desig} is neither top nor "
                            "bottom; nothing was placed", "applied": 0}
            layer_str = str(layer) if layer else ""
            ops.append(f"{desig},{x_str},{y_str},{rot_str},{layer_str}")
        if not ops:
            return {"error": "No valid placements provided", "applied": 0,
                    "skipped": skipped}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.import_placement", {"placements": "|".join(ops)}
        )
        if skipped and isinstance(result, dict):
            result["skipped"] = skipped
        return result

    @mcp.tool()
    async def pcb_add_teardrops(
        scope: str = "all",
        via_th_pads: Optional[bool] = None,
        smd_pads: Optional[bool] = None,
        tracks: Optional[bool] = None,
        t_junctions: Optional[bool] = None,
        force: Optional[bool] = None,
        adjust_size: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Add teardrops through Altium's Teardrops dialog.

        With Dialogs Automatic (Config tab) the tool sets Add, the scope
        and the options given, then OK; None keeps the dialog's value.
        Otherwise the dialog waits for the user. A repour can delete them.
        The board is put in 2D view first: Altium runs no Teardrops in 3D.

        Args:
            scope: "all" or "selected".
            via_th_pads, smd_pads, tracks, t_junctions: Objects to treat.
                Altium's dialog starts with T-junctions off: pass
                ``t_junctions=True`` for teardrops where tracks meet.
            force: Place even where a rule is broken.
            adjust_size: Shrink one that would not fit.

        Returns:
            ``teardrops_before``, ``teardrops_after``, ``view``, ``dialog``;
            ``ok`` false with a ``reason`` when the dialog did not come up.
        """
        return await _teardrops("Add", scope, {
            "Via/TH Pad": via_th_pads, "SMD Pad": smd_pads, "Tracks": tracks,
            "T-Junction": t_junctions, "Force teardrops": force,
            "Adjust teardrop size": adjust_size})

    @mcp.tool()
    async def pcb_remove_teardrops(scope: str = "all") -> dict[str, Any]:
        """Remove teardrops, as pcb_add_teardrops with Remove.

        Args:
            scope: "all" or "selected".
        """
        return await _teardrops("Remove", scope, {})

    @mcp.tool()
    async def pcb_autoplace_silkscreen(
        silk_clearance_mils: float | None = None,
        mask_clearance_mils: float | None = None,
        mask_expansion_mils: float = 4,
        designators: list[str] | None = None,
        rotations: list[float] | None = None,
    ) -> dict[str, Any]:
        """Move designators that break silk clearance to a clear position.

        A visible designator that is closer than the silk clearance to
        anything else on its overlay layer (component outlines, texts,
        fills), closer than the mask clearance to a pad's mask opening on
        its side, or off the board, is tried at a ring of auto-position
        anchors and left on the first that clears. A designator that is
        already clear is not touched, and one no anchor clears goes back
        where it was and is listed in ``unplaced_designators`` for a
        person. First-fit on bounding rectangles, so it errs towards
        "blocked"; run DRC after.

        Args:
            silk_clearance_mils: Silk to silk clearance. ``None`` reads the
                board's Silk To Silk rule.
            mask_clearance_mils: Silk to solder mask clearance. ``None``
                reads the board's Silk To Solder Mask rule.
            mask_expansion_mils: How far a pad's mask opening extends past
                its copper (default 4, Altium's default).
            designators: Only these components. ``None`` means all.
            rotations: Reading directions in board degrees, tried in
                order (``[0, 90]``: horizontal, else vertical). A
                designator at none of them is turned even when clear;
                each angle gets the whole anchor ring before the next.
                One that nothing clears keeps its own angle and place.
                Different parts, different directions: ``items``.

        Refused with NO_CLEARANCE, moving nothing, when a clearance is
        neither given nor readable from an enabled rule.

        Returns:
            ``placed``, ``turned`` (placed at a new angle),
            ``already_clear``, ``unplaced``, ``hidden``,
            ``total``, the placed and unplaced designators, and each
            clearance used with its source (``argument`` or the rule's
            name). ``skipped`` is ``unplaced + hidden``.
        """
        params: dict[str, str] = {"mask_expansion_mils": str(float(mask_expansion_mils))}
        for name, val in (("silk_clearance_mils", silk_clearance_mils),
                          ("mask_clearance_mils", mask_clearance_mils)):
            if val is not None:
                if val < 0:
                    return {"ok": False, "reason": f"{name} cannot be negative"}
                params[name] = str(float(val))
        if mask_expansion_mils < 0:
            return {"ok": False, "reason": "mask_expansion_mils cannot be negative"}
        if designators:
            bad = [d for d in designators if "|" in str(d)]
            if bad:
                return {"ok": False,
                        "reason": f"a designator cannot contain |: {bad[0]}"}
            params["designators"] = "|".join(str(d) for d in designators)
        if rotations:
            try:
                params["rotations"] = "|".join(format_length(float(r))
                                               for r in rotations)
            except (TypeError, ValueError):
                return {"ok": False,
                        "reason": "rotations are angles in degrees"}
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.autoplace_silkscreen", params)

    @mcp.tool()
    async def pcb_tune_length(
        net: str,
        add_length_mils: float,
        x_mils: float,
        y_mils: float,
        layer: str = "TopLayer",
        amplitude_mils: float = 40,
        width_mils: float = 6,
    ) -> dict[str, Any]:
        """Add approximate routed length to a net with a square serpentine.

        Lays a square meander on `net` at (x_mils, y_mils) sized to add about
        `add_length_mils`, then reports the net's routed length before and
        after.

        Open-loop and NOT DRC-checked: you choose where the meander goes and
        check clearance afterwards (`pcb_run_drc`). Finish in Altium's
        interactive tuner if needed; that one cannot be scripted.

        Args:
            net: net name.
            add_length_mils: target length to add (mils).
            x_mils, y_mils: anchor point of the meander (mils).
            layer: routing layer (default TopLayer).
            amplitude_mils: meander height; bump count = add_length / (2*amplitude).
            width_mils: track width.

        Returns:
            {"length_before_mils", "length_after_mils", "added_mils", "bumps",
             "drc_checked": false}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.tune_length",
            {
                "net": net,
                "add_length_mils": add_length_mils,
                "x_mils": x_mils,
                "y_mils": y_mils,
                "layer": layer,
                "amplitude_mils": amplitude_mils,
                "width_mils": width_mils,
            },
        )

    @mcp.tool()
    async def pcb_panelize(
        child_path: str,
        board_width_mils: float,
        board_height_mils: float,
        rows: int = 2,
        cols: int = 2,
        col_gap_mils: float = 100,
        row_gap_mils: float = 100,
        border_mils: float = 200,
        tooling_holes: bool = True,
        fiducials: bool = True,
    ) -> dict[str, Any]:
        """Build a production panel on the CURRENT (blank) PCB document.

        Open a new empty .PcbDoc and run this on it. Creates an embedded-board
        array of `child_path`, a rectangular panel outline, corner tooling
        holes, and fiducials. Supply the source board size
        (`board_width_mils` / `board_height_mils`).

        Args:
            child_path: path to the source .PcbDoc to array.
            board_width_mils, board_height_mils: source board size (mils).
            rows, cols: array dimensions.
            col_gap_mils, row_gap_mils: spacing between adjacent boards.
            border_mils: rail width around the array (also half the tooling inset).
            tooling_holes, fiducials: whether to add them.

        Returns:
            {"panel_width_mils", "panel_height_mils", "rows", "cols",
             "tooling_holes", "fiducials"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.panelize",
            {
                "child_path": child_path,
                "board_width_mils": board_width_mils,
                "board_height_mils": board_height_mils,
                "rows": rows,
                "cols": cols,
                "col_gap_mils": col_gap_mils,
                "row_gap_mils": row_gap_mils,
                "border_mils": border_mils,
                "tooling_holes": tooling_holes,
                "fiducials": fiducials,
            },
        )

    @mcp.tool()
    async def pcb_delete_invalid_objects() -> dict[str, Any]:
        """Remove degenerate primitives from the active PCB.

        Deletes zero-length tracks and zero-area regions (board hygiene that
        accumulates from edits and imports). Returns the count removed.
        Free objects only: primitives of a placed component, a polygon pour
        or a dimension belong to their owner and are left alone (a
        zero-length track in a footprint is a round dot, often a pin-1
        mark).

        Returns:
            {"removed": N}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.delete_invalid_objects", {})

    @mcp.tool()
    async def pcb_audit_pad_center_connected() -> dict[str, Any]:
        """Find pads whose center has no copper entering it (acid-pad check).

        For every netted pad, checks that a track / arc / via on the same net
        reaches the pad centroid. A pad connected only at its edge (an "acid
        pad") can fail in fab. Read-only; reports offenders with designator,
        pad, net, and location.

        Returns:
            {"checked": N, "offenders": M, "items": [...]}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.audit_pad_center_connected", {})

    @mcp.tool()
    async def pcb_auto_size_board_outline(margin_mils: float = 100) -> dict[str, Any]:
        """Fit the board outline around the embedded-board array(s) plus a margin.

        Use after `pcb_panelize` (or any embedded-board layout) to size the
        panel outline to its content. Unions the embedded boards' extents, adds
        `margin_mils` on every side, and converts the result to the board
        outline.

        Args:
            margin_mils: border added on each side (default 100).

        Returns:
            {"width_mils", "height_mils"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.auto_size_board_outline", {"margin_mils": margin_mils}
        )

    @mcp.tool()
    async def pcb_normalize_vias(
        size_mils: float | None = None,
        hole_mils: float | None = None,
        net: str = "",
        from_size_mils: float | None = None,
        from_hole_mils: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Set free vias to their Routing Via rule's sizes, or to given ones.

        Without ``size_mils``/``hole_mils``, each via takes its dominant
        Routing Via rule's preferred diameter and hole. A rule in template
        mode ("Templates Used To Check Via") is refused for its vias, since
        its size fields are not what it checks: use pcb_apply_via_template.
        Any target without an annular ring is refused.
        Refused vias are left as they were.

        Args:
            size_mils, hole_mils: An explicit diameter and hole, together.
            net: Only vias on this net.
            from_size_mils, from_hole_mils: Only vias at this size now
                (within 0.05 mil), e.g. to fix one group.
            dry_run: Report what would change and change nothing.

        Returns:
            ``changed``, ``unchanged``, ``failed`` (did not read back), the
            refusal counts, and ``before``/``after``: vias counted by
            "diameter/hole" in mils. ``success`` is false when any via was
            refused or failed.
        """
        if (size_mils is None) != (hole_mils is None):
            return {"ok": False,
                    "reason": "give size_mils and hole_mils together, or neither"}
        params: dict[str, str] = {"dry_run": "true" if dry_run else "false"}
        for key, val in (("size_mils", size_mils), ("hole_mils", hole_mils),
                         ("from_size_mils", from_size_mils),
                         ("from_hole_mils", from_hole_mils)):
            if val is not None:
                if not val > 0:
                    return {"ok": False, "reason": f"{key} must be above zero"}
                params[key] = str(float(val))
        if size_mils is not None and not size_mils > hole_mils:
            return {"ok": False,
                    "reason": "size_mils must be larger than hole_mils (annular ring)"}
        if net:
            params["net"] = net
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.normalize_vias", params)

    @mcp.tool()
    async def pcb_apply_via_template(
        source_x: float,
        source_y: float,
        net: str = "",
        from_size_mils: float | None = None,
        from_hole_mils: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Make free vias match a source via: its via template, hole and diameter.

        Point at a via using the wanted template; every other free via, or
        those matching the filters, takes its template link, mode, hole
        and diameter, e.g. to meet a template-mode Routing Via rule
        (AD22+). Diameter and hole are read back, the link cannot be, so
        check one via in Properties. Larger vias can break clearance: run
        DRC.

        Args:
            source_x, source_y: A point on the source via, in mils.
            net: Only vias on this net.
            from_size_mils, from_hole_mils: Only vias at this size now.
            dry_run: Report what would change and change nothing.

        Returns:
            ``source`` (position, size, hole, net), ``changed``, ``failed``,
            ``before``/``after`` counted by "diameter/hole" in mils.
            Refused with LOCAL_STACK for a source with a per-layer stack
            and NO_ANNULAR_RING for a source without a ring.
        """
        params: dict[str, str] = {
            "source_x": str(float(source_x)),
            "source_y": str(float(source_y)),
            "dry_run": "true" if dry_run else "false",
        }
        for key, val in (("from_size_mils", from_size_mils),
                         ("from_hole_mils", from_hole_mils)):
            if val is not None:
                if not val > 0:
                    return {"ok": False, "reason": f"{key} must be above zero"}
                params[key] = str(float(val))
        if net:
            params["net"] = net
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.apply_via_template", params)

    @mcp.tool()
    async def pcb_copy_designators_to_mech(layer: str = "Mechanical1") -> dict[str, Any]:
        """Copy each component designator onto a mechanical layer (assembly prep).

        Places a `.Designator` special-string text on `layer` over every
        component, for an assembly drawing that survives silkscreen edits.

        Args:
            layer: target mechanical layer (default Mechanical1).

        Returns:
            {"copied": N, "layer": "..."}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.copy_designators_to_mech", {"layer": layer}
        )

    @mcp.tool()
    async def pcb_resize_designators(
        designators: Optional[list[str]] = None,
        top_layer: str = "",
        bottom_layer: str = "",
        smallest_mm: float = 0.1,
        largest_mm: float = 1.0,
        stroke_share: float = 0.25,
        stroke_cap_mm: float = 0.254,
        dry_run: bool = True,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Resize, turn and centre designators to fit their parts, for an
        assembly drawing.

        A stroke font centred on the part, along its longer side, the characters
        sharing that side but no taller than the part is wide, kept between
        ``smallest_mm`` and ``largest_mm``; the stroke is ``stroke_share`` of
        the height, at most ``stroke_cap_mm``. Bottom parts read mirrored;
        upright parts turn 90 degrees on the top and 270 on the bottom. The
        outline is the part without its designator and comment. Run it
        again after parts move.

        Args:
            designators: Only these parts; empty for every part.
            top_layer, bottom_layer: Layers to move the texts to, usually two
                mechanical layers of an assembly drawing ("Mechanical10",
                "Mechanical11"). Empty leaves each text on its layer.
            smallest_mm, largest_mm, stroke_share, stroke_cap_mm: The bounds.
            dry_run: True (default) only plans; False writes and reads back.
            board_path: The .PcbDoc; defaults to the focused board.

        Returns:
            ``plan`` per part (height, stroke, angle, mirrored, ``move_to``;
            ``limited_by_width`` and ``natural_mm`` where they apply),
            ``turned``, ``limited_by_width``; once written also ``held``,
            ``refused``, ``missing`` and ``wrong`` (part and what read back
            differently).
        """
        from ..design.designator_sizing import (DesignatorLimits, batch_op,
                                                shortfalls, size_designator)

        limits = DesignatorLimits(smallest_mm=smallest_mm, largest_mm=largest_mm,
                                  stroke_share=stroke_share, stroke_cap_mm=stroke_cap_mm,
                                  top_layer=top_layer.strip(),
                                  bottom_layer=bottom_layer.strip())
        if limits.problems():
            return {"ok": False, "reason": "; ".join(limits.problems())}
        names = [d.strip() for d in designators or [] if d.strip()]
        if any(c in d for d in names for c in ("|", ";", "=", "~~")):
            return {"ok": False, "reason": "a designator holds | ; = or ~~"}
        on_board = {"board_path": board_path} if board_path else {}
        bridge = get_bridge()
        read = await bridge.send_command_async(
            "pcb.part_outlines", {**on_board, "designators": "|".join(names)}, timeout=300.0)
        if not isinstance(read, dict) or "parts" not in read:
            return read
        parts = {p["designator"]: p for p in read["parts"]}
        plans = [size_designator(p, limits) for p in parts.values()]
        out: dict[str, Any] = {
            "board": read.get("board"), "dry_run": dry_run, "parts": len(plans),
            "turned": [p["designator"] for p in plans if p["angle"]],
            "limited_by_width": [p["designator"] for p in plans if p.get("limited_by_width")],
            "plan": plans}
        if dry_run or not plans:
            return out
        wrote = await bridge.send_command_async(
            "pcb.set_designator_texts",
            {**on_board, "ops": "~~".join(batch_op(p) for p in plans)}, timeout=600.0)
        if not isinstance(wrote, dict) or "parts" not in wrote:
            return {**out, "write": wrote}
        planned = {p["designator"]: p for p in plans}
        wrong = []
        for row in wrote["parts"]:
            name = row.get("designator")
            issues = [] if row.get("held") else ["Altium did not keep the write"]
            if name in planned:
                issues += shortfalls(planned[name], parts[name], row.get("label") or {})
            if issues:
                wrong.append({"designator": name, "issues": issues})
        out.update(held=wrote.get("held"), refused=wrote.get("refused"),
                   missing=wrote.get("missing"), wrong=wrong)
        return out

    @mcp.tool()
    async def pcb_trim_extend_track(
        from_x: float,
        from_y: float,
        to_x: float,
        to_y: float,
        tolerance_mils: float = 5,
    ) -> dict[str, Any]:
        """Trim or extend one track endpoint along the track's own slope.

        Finds the track endpoint nearest (from_x, from_y), then slides it to
        the perpendicular projection of (to_x, to_y) onto that track's line.
        The track stays collinear (no bend introduced) and the opposite end
        stays put, so this cleanly lengthens a track up to a target or pulls
        it back. All coordinates in mils.

        Args:
            from_x, from_y: Picks which endpoint moves (nearest one wins).
            to_x, to_y: Target the moving end is projected toward.
            tolerance_mils: How close (from_x, from_y) must be to a real
                endpoint (default 5).

        Returns:
            {"moved_end", "old_x", "old_y", "new_x", "new_y", "layer"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.trim_extend_track",
            {
                "from_x": str(from_x),
                "from_y": str(from_y),
                "to_x": str(to_x),
                "to_y": str(to_y),
                "tolerance_mils": str(tolerance_mils),
            },
        )

    @mcp.tool()
    async def pcb_cleanup_tracks(
        mode: str = "slivers",
        min_length_mils: float = 1,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Tidy stray track geometry: delete slivers and/or merge collinear runs.

        Modes:
        - "slivers" (default): delete every track shorter than
          min_length_mils. Catches the zero/near-zero stubs left behind by
          editing.
        - "merge": join two collinear, same-layer, same-width, same-net tracks
          that meet end to end into a single track. The merge only fires when
          the shared point is a clean degree-2 junction (exactly those two
          track ends, with no via, pad, arc, or third track present), so it is
          safe to run on routed copper without breaking connectivity.
        - "both": slivers pass, then merge pass.

        A straight chain of any number of tracks becomes one track. Free
        tracks on every layer are taken; a footprint's own, a pour's and a
        dimension's are not. The whole change is one edit in Altium.
        Stepped runs are pcb_tidy_tracks' work, not this tool's.

        Args:
            mode: "slivers", "merge", or "both" (default "slivers").
            min_length_mils: Sliver threshold (default 1).
            dry_run: Work the change out and match it to the board
                without writing it.

        Returns:
            {"slivers_deleted", "merged", "mode", "tracks" (looked at),
            "joints_kept" (straight joints left alone, by why: junction,
            pad, via, arc, third_track, net_unknown), "map" (what was
            matched and applied)}.
        """
        import asyncio
        from pathlib import Path

        from ..config import get_config
        from ..geometry_map import COORD_PER_MIL, _norm_layer, parse_dump
        from ..layout import cleanup
        from ..layout.read_altium import board_stamp, read_live_board

        if mode not in ("slivers", "merge", "both"):
            return {"success": False, "error": "mode is slivers, merge or both"}
        bridge = get_bridge()
        stamp = await asyncio.to_thread(
            board_stamp, lambda cmd, params: bridge.send_command(cmd, params, timeout=60.0))
        board_path = str((stamp or {}).get("file") or "")
        if not board_path:
            return {"success": False, "error": "NO_PCB: no board is in front"}
        workspace = Path(bridge.config.workspace_dir)
        dump_path = workspace / "cleanup_tracks_dump.tsv"
        dumped = await bridge.send_command_async(
            "pcb.dump_free_primitives",
            {"out_path": str(dump_path), "board_path": board_path, "kinds": "track"},
            timeout=_GEOMETRY_MAP_TIMEOUT)
        if not isinstance(dumped, dict) or "tracks" not in dumped:
            return dumped
        import locale
        dump = parse_dump(dump_path.read_text(
            encoding=locale.getpreferredencoding(False), errors="replace"))

        # A net is known for copper only, from the board read; a merge
        # needs it, a sliver does not.
        nets: dict[tuple, Optional[str]] = {}
        block = None
        others: list = []
        copper: set[str] = set()
        if mode != "slivers":
            try:
                board = await asyncio.to_thread(read_live_board, board_path)
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                return {"success": False, "error": f"board read failed: {exc}"}
            copper = {_norm_layer(n) for n in board.copper_layers()}
            for t in board.tracks:
                if t.comp:
                    others.append(cleanup.Piece(_norm_layer(t.layer), t.x1, t.y1,
                                                t.x2, t.y2, t.width, t.net))
                    continue
                key = (_norm_layer(t.layer),
                       frozenset(((round(t.x1, 2), round(t.y1, 2)),
                                  (round(t.x2, 2), round(t.y2, 2)))))
                # Two tracks on the same ends with different nets: not known.
                nets[key] = t.net if nets.get(key, t.net) == t.net else None
            found = cleanup.blockers(board)

            def block(layer, s):
                return found(names.get(layer, layer), s)
            names = {_norm_layer(n): n for n in board.copper_layers()}

        pieces = []
        for _ord, lyr, w, x1, y1, x2, y2 in dump.tracks:
            layer = _norm_layer(dump.layers.get(lyr, str(lyr)))
            ends = [v / COORD_PER_MIL for v in (x1, y1, x2, y2)]
            net: Optional[str] = ""
            if layer in copper:
                net = nets.get((layer, frozenset(((round(ends[0], 2), round(ends[1], 2)),
                                                  (round(ends[2], 2), round(ends[3], 2))))))
            pieces.append(cleanup.Piece(layer, *ends, w / COORD_PER_MIL, net))
        todo = cleanup.plan(pieces, mode, float(min_length_mils), block, others)
        out: dict[str, Any] = {
            "slivers_deleted": len(todo.slivers), "merged": todo.merged, "mode": mode,
            "tracks": len(pieces), "joints_kept": todo.kept_joints, "dry_run": dry_run}
        if not todo.slivers and not todo.merges:
            return out

        def key(t):
            return [t.x1, t.y1, t.x2, t.y2]
        geometry_map = {
            "tracks": [{"layer": t.layer, "width": t.width, "key": key(t), "new": new}
                       for t, new, _gone in todo.merges],
            "delete": [{"kind": "track", "layer": t.layer, "width": t.width, "key": key(t)}
                       for t in todo.slivers + [g for _t, _n, gone in todo.merges for g in gone]]}
        map_path = get_config().workspace_dir / "cleanup_tracks_map.json"
        map_path.write_text(json.dumps(geometry_map), encoding="utf-8")
        out["map"] = _map_summary(await pcb_apply_geometry_map(
            map_path=str(map_path), board_path=board_path, kinds="track",
            dry_run=dry_run, repour=False))
        return out

    @mcp.tool()
    async def pcb_unroute(
        expect_file: str,
        nets: Optional[list[str]] = None,
        include_locked: bool = False,
        checkpoint: bool = True,
    ) -> dict[str, Any]:
        """Take up the focused board's routing: its tracks, arcs and vias.

        Removes the free tracks and arcs on signal layers, and the free
        vias, that carry a net. Never removes a footprint's own copper,
        polygons or their hatching, dimensions, keepouts, or copper with
        no net (an antenna, a logo, a heat spreader): those are drawn,
        not routed. Locked routing stays unless ``include_locked``, since
        locking is how a designer keeps a route. Polygons are not
        repoured; ``pcb_repour_polygons`` does that.

        Refuses unless the focused board is ``expect_file``. With
        ``checkpoint`` (default), first snapshots the board's folder as it
        is ON DISK, so it can be restored with ``app_restore_checkpoint``;
        unsaved edits in the editor are not in it, so save first if there
        are any.

        For other selections of board copper, ``obj_delete`` (one filter
        or a list as ``items``) takes a board type with a filter, e.g.
        ``eTrackObject`` with ``Layer=TopLayer|InComponent=false``.

        Args:
            expect_file: full path of the board to un-route.
            nets: take up only these nets' routing. None takes every
                net's. A name that is not a net on the board refuses the
                whole call and nothing is removed.
            include_locked: take locked routing as well (default False).
            checkpoint: take a checkpoint first (default True).

        Returns:
            ``{"tracks", "arcs", "vias", "nets", "kept_locked", "failed",
            "checkpoint"}``: how many of each were removed, how many nets
            they were on, and how many locked primitives stayed. Or
            ``{"error": ...}``.
        """
        from pathlib import Path

        from ..layout.read_altium import _same_file

        if nets is not None and not nets:
            return {"error": "nets is empty; pass None to take up every net's routing"}
        bad = [n for n in (nets or []) if "," in n]
        if bad:
            return {"error": f"a net name with a comma cannot be sent: {bad}"}
        bridge = get_bridge()
        head = await bridge.send_command_async("pcb.get_layout_model", {"section": "board"},
                                                timeout=120.0)
        focused = str((head or {}).get("file", ""))
        if not _same_file(focused, expect_file):
            return {"error": f"the focused board is {focused or '(none)'}, not {expect_file}; "
                             "nothing was removed"}
        out: dict[str, Any] = {}
        if checkpoint:
            from ..checkpoint import CheckpointStore, take
            from ..config import get_config
            cp = CheckpointStore(get_config().workspace_dir / "checkpoints")
            info = await take(bridge, cp, Path(expect_file).parent, label="before pcb_unroute")
            out["checkpoint"] = info.summary()
        # The board's own spelling of its path, so the script's check
        # compares like with like.
        res = await bridge.send_command_async(
            "pcb.unroute",
            {"expect_file": focused, "nets": ",".join(nets or []),
             "include_locked": "true" if include_locked else "false"},
            timeout=600.0,
        )
        if isinstance(res, dict):
            out.update(res)
        return out

    @mcp.tool()
    async def pcb_place_thieving_pads(
        layer: str = "TopLayer",
        pad_size_mils: float = 20,
        pitch_mils: float = 50,
        clearance_mils: float = 15,
        margin_mils: float = 100,
    ) -> dict[str, Any]:
        """Fill bare copper area with a grid of isolated thieving pads.

        Drops a regular grid of small round pads on `layer`, inside the board
        outline minus `margin_mils`. A grid point is skipped whenever any
        existing primitive (track, arc, via, pad, fill, region, polygon, or
        component body) sits within half-pad + clearance of it, so pads land
        only in genuinely empty regions. Pads carry no net. Evens out plating
        current on sparse boards. Capped at 5000 pads per run.

        Args:
            layer: Copper layer to populate (default TopLayer).
            pad_size_mils: Pad diameter (default 20).
            pitch_mils: Grid spacing (default 50).
            clearance_mils: Keep-out from existing copper (default 15).
            margin_mils: Inset from board edge (default 100).

        Returns:
            {"placed", "scanned", "layer"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.place_thieving_pads",
            {
                "layer": layer,
                "pad_size_mils": str(pad_size_mils),
                "pitch_mils": str(pitch_mils),
                "clearance_mils": str(clearance_mils),
                "margin_mils": str(margin_mils),
            },
            timeout=180.0,
        )

    @mcp.tool()
    async def pcb_move_tracks_to_layer(
        net_name: str,
        target_layer: str,
        via_size_mils: float = 50,
        via_hole_mils: float = 28,
    ) -> dict[str, Any]:
        """Move all tracks of a net to one layer, adding vias where needed.

        Relayers every track of `net_name` onto `target_layer`, then drops a
        via at each same-net single-layer (SMD) pad that is NOT on the target
        layer, since that pad can now only connect through a layer change.
        Multilayer (through-hole) pads need no via. This flattens a net's
        routing onto one layer, so use it deliberately. Tracks only (arcs
        stay where they are), and every track of the net moves: those
        inside footprints and a hatched pour's tracks too.

        Args:
            net_name: Net whose tracks move.
            target_layer: Destination signal layer (e.g. "BottomLayer").
            via_size_mils: Via pad diameter for added vias (default 50).
            via_hole_mils: Via hole diameter (default 28).

        Returns:
            {"net", "target_layer", "moved", "vias_added"}.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.move_tracks_to_layer",
            {
                "net_name": net_name,
                "target_layer": target_layer,
                "via_size_mils": str(via_size_mils),
                "via_hole_mils": str(via_hole_mils),
            },
            timeout=120.0,
        )

    @mcp.tool()
    async def pcb_bevel_polygon_corners(
        index: int = 0,
        net_name: str = "",
        bevel_mils: float = 25,
    ) -> dict[str, Any]:
        """Chamfer the corners of a copper polygon pour.

        Replaces each sharp vertex with two points set back along its edges by
        bevel_mils (auto-clamped so neighbouring bevels never overlap), giving
        every corner a straight 45-style cut. Only straight-outline polygons
        are handled, a polygon containing arc segments is left untouched. The
        polygon is repoured after the edit.

        Args:
            index: Which polygon to bevel (0-based, in board iteration order).
            net_name: If set, count only polygons on this net when applying
                index.
            bevel_mils: Set-back distance per edge (default 25).

        Returns:
            {"beveled", "index", "orig_vertices", "new_vertices", "bevel_mils"},
            or an error code (NOT_FOUND / BAD_POLYGON / HAS_ARC).
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.bevel_polygon_corners",
            {"index": str(index), "net_name": net_name, "bevel_mils": str(bevel_mils)},
        )

    @mcp.tool()
    async def pcb_plan_placement(
        designators: Optional[list[str]] = None,
        fixed: Optional[list[str]] = None,
        region: Optional[dict[str, float]] = None,
        iterations: int = 400,
        grid_mils: float = 5.0,
        clearance_mils: float = 15.0,
        max_net_fanout: int = 0,
        exclude_nets: Optional[list[str]] = None,
        critical_nets: Optional[list[str]] = None,
        critical_weight: float = 3.0,
        edge_parts: Optional[dict[str, str]] = None,
        keepout_groups: Optional[dict[str, str]] = None,
        match_groups: Optional[dict[str, str]] = None,
        match_roles: Optional[dict[str, str]] = None,
        plan_json: Optional[Union[str, dict]] = None,
        reseed_grid: bool = False,
        optimize_rotation: bool = True,
        engine: str = "refine",
        restarts: int = 1,
        render_png: Optional[str] = None,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Auto-place components to shorten wirelength, legally. Dry-run by
        default: returns proposed moves and metrics, changes nothing.

        Reads the netlist and each footprint's real bounding box, then
        minimises half-perimeter wirelength (HPWL) inside the outline with
        no same-layer overlaps. Parts on opposite layers may overlap.
        Workflow: run with apply=False, check ``summary``,
        ``hpwl_improvement_pct``, ``overlap_pairs_after`` and ``moves``,
        then run again with apply=True to commit in one transaction.

        Args:
            designators: Only these move; the rest stay put but still pull
                their nets and block overlaps. Default: all but ``fixed``.
            fixed: Designators held in place. You choose them; nothing is
                guessed from prefixes.
            region: Bounds {x1, y1, x2, y2} in mils. Default: the board
                outline's bounding box.
            iterations: Relaxation steps (default 400).
            grid_mils: Snap grid for final positions (default 5).
            clearance_mils: Extra spacing between parts (default 15).
            max_net_fanout: Ignore nets on more components than this
                (0 = keep all; ~20 drops power planes).
            exclude_nets: Net names to ignore, e.g. ["GND"].
            critical_nets: Nets whose pull is multiplied by
                ``critical_weight`` so they come out shortest.
            critical_weight: Multiplier for critical nets (default 3,
                clamped to 1..20).
            edge_parts: {refdes: "L"|"R"|"T"|"B"}: seat a part against that
                board edge (connectors, mounting holes).
            keepout_groups: {refdes: group}: parts in different groups are
                pushed apart, e.g. switching vs analog. construct only.
            match_groups: {refdes: group}: parts in one group are kept
                adjacent even without a shared net (matched pairs).
                construct only.
            match_roles: {refdes: role} within a match group (e.g. A/B):
                drives each role's centroid together for a common-centroid
                (ABBA) layout. Needs match_groups; construct only.
            plan_json: Your DesignPlan (JSON or dict). Adds match groups
                from differential nets and keepout groups from analog vs
                digital roles; explicit groups win. Echoed in
                ``auto_constraints``.
            reseed_grid: Re-place from scratch instead of refining current
                positions (unplaced or scrambled boards only).
            optimize_rotation: Also pick 0/90/180/270 per top-side part to
                point pins at their nets (default True).
            engine: "refine" (default) nudges current positions;
                "construct" places from scratch with a multi-term objective
                (wirelength, overlap, edge, decoupling, connectors,
                thermal) and sizes the board.
            restarts: construct only: run this many seeded restarts and
                keep the best legal result (default 1).
            render_png: Path for a preview image of the proposal, returned
                as ``preview_png`` (``preview_error`` on failure).
            apply: Commit the moves (default False).

        Returns:
            ``dry_run``, ``engine``, counts (component, movable, fixed,
            net, pin), ``summary`` (read first), ``hpwl_before/after`` and
            ``hpwl_improvement_pct``, ``overlap_pairs_before/after``,
            ``objective_report`` (each term unweighted plus
            ``weighted_total``, ``legal``, ``utilization``),
            ``net_length_report`` (``longest_nets``,
            ``critical_net_spans``), ``ratsnest`` (``signal_crossings``
            predicts layer changes), ``decoupling_report`` ([{decap, ic,
            distance_mils}], worst first, found from connectivity),
            ``suggested_board`` (construct only), ``moved_count``,
            ``rotated_count``, ``moves`` [{designator, from, to}] in
            mils/degrees, ``region``, ``notes``, and ``apply_result`` when
            applied.
        """
        bridge = get_bridge()

        comp_resp = await bridge.send_command_async("pcb.get_components", {})
        raw_comps = comp_resp.get("components") if isinstance(comp_resp, dict) else None
        if not raw_comps:
            return {
                "error": "NO_COMPONENTS",
                "reason": "pcb.get_components returned no components",
                "raw": comp_resp,
            }

        # Resolve placement region from the board outline if not given.
        region_used: dict[str, float]
        if region and all(k in region for k in ("x1", "y1", "x2", "y2")):
            region_used = {k: float(region[k]) for k in ("x1", "y1", "x2", "y2")}
        else:
            outline = await bridge.send_command_async("pcb.get_board_outline", {})
            br = outline.get("bounding_rect") if isinstance(outline, dict) else None
            if not br:
                return {
                    "error": "NO_BOARD_OUTLINE",
                    "reason": "No board outline; pass an explicit region "
                    "{x1, y1, x2, y2} in mils.",
                    "raw": outline,
                }
            region_used = {
                "x1": float(br.get("left", 0)),
                "y1": float(br.get("bottom", 0)),
                "x2": float(br.get("right", 0)),
                "y2": float(br.get("top", 0)),
            }

        # Build the solver's component list. Capture each part's centroid,
        # origin, current rotation, bbox (for the pad->component spatial
        # join), and C0 = the centroid's offset from the origin at
        # rotation 0 -- needed to convert a solved (centroid, rotation)
        # back to an Altium move (which sets the origin and rotates about
        # it).
        def _is_orthogonal(deg: float) -> bool:
            return abs((deg % 90.0)) < 0.5 or abs((deg % 90.0) - 90.0) < 0.5

        fixed_set = {str(d).strip() for d in (fixed or []) if str(d).strip()}
        selected = {str(d).strip() for d in (designators or []) if str(d).strip()}
        geom: dict[str, dict[str, Any]] = {}
        place_comps: list[PlaceComp] = []
        comp_by_ref: dict[str, PlaceComp] = {}
        all_designators: list[str] = []
        for c in raw_comps:
            ref = str(c.get("designator", "")).strip()
            if not ref:
                continue
            all_designators.append(ref)
            bbox = c.get("bbox") or {}
            try:
                w = max(1.0, float(bbox.get("width", 0)))
                h = max(1.0, float(bbox.get("height", 0)))
                x1 = float(bbox.get("x1", 0))
                y1 = float(bbox.get("y1", 0))
                x2 = float(bbox.get("x2", 0))
                y2 = float(bbox.get("y2", 0))
                ox = float(c.get("x", 0))
                oy = float(c.get("y", 0))
                rot = float(c.get("rotation", 0) or 0)
            except (TypeError, ValueError):
                continue
            cx = (x1 + x2) / 2.0
            cy = (y1 + y2) / 2.0
            layer = str(c.get("layer", "Top")) or "Top"
            # C0 = back-rotated centroid-from-origin vector (rotation 0).
            c0 = rotate_offset(cx - ox, cy - oy, -rot)
            geom[ref] = {
                "cx": cx, "cy": cy, "ox": ox, "oy": oy, "rot": rot,
                "c0": c0,
                "bbox": (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)),
                "layer": layer,
            }
            # Fixed if explicitly pinned, or (when a selection is given)
            # not part of the selected set.
            is_fixed = ref in fixed_set or (bool(selected) and ref not in selected)
            pc = PlaceComp(
                ref=ref,
                w=w,
                h=h,
                cx=cx,
                cy=cy,
                layer=layer,
                fixed=is_fixed,
                rotation=rot,
            )
            place_comps.append(pc)
            comp_by_ref[ref] = pc

        if not place_comps:
            return {"error": "NO_PLACEABLE_COMPONENTS", "raw": comp_resp}

        # Build the net graph from the compiled netlist. One batch IPC.
        net_resp = await bridge.send_command_async(
            "project.get_connectivity_batch",
            {"designators": "~~".join(all_designators)},
            timeout=180.0,
        )
        exclude = {str(n).strip().upper() for n in (exclude_nets or [])}
        critical = {str(n).strip().upper() for n in (critical_nets or [])}
        crit_w = max(1.0, min(float(critical_weight), 20.0))
        # refdes -> edge band, validated to the four sides. Tag the matching
        # placed component so the solver seats it against that board edge.
        edge_band_of = {
            str(r).strip(): str(b).strip().upper()[:1]
            for r, b in (edge_parts or {}).items()
            if str(b).strip().upper()[:1] in ("L", "R", "T", "B")
        }
        for ref, band in edge_band_of.items():
            pc = comp_by_ref.get(ref)
            if pc is not None:
                pc.edge = True
                pc.edge_band = band
        # Role-driven auto-constraints: when the planner hands us its plan, we
        # derive the matched-pair (differential) match_groups and the
        # mixed-signal (analog/digital) keepout_groups from the plan's net
        # roles and MERGE them under the explicit args. Explicit tags win on a
        # per-refdes conflict, so the planner can always override. No-op when
        # plan_json is absent or the plan has no differential / mixed-signal
        # structure, so existing callers are unaffected.
        auto_constraints: dict[str, Any] = {}
        if plan_json is not None:
            try:
                from ..design.placement_constraints import (
                    infer_placement_constraints,
                    merge_groups,
                )
                from ..design.plan import DesignPlan
                _payload = (plan_json if isinstance(plan_json, dict)
                            else json.loads(plan_json))
                _plan = DesignPlan.model_validate(_payload)
                _c = infer_placement_constraints(_plan)
                match_groups = merge_groups(_c.match_groups, match_groups)
                keepout_groups = merge_groups(_c.keepout_groups, keepout_groups)
                auto_constraints = {
                    "match_groups_inferred": _c.match_groups,
                    "keepout_groups_inferred": _c.keepout_groups,
                }
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                auto_constraints = {"plan_json_error": str(exc)}
        # Mixed-signal keep-apart tags: parts in DIFFERENT groups are pushed
        # apart by the separation term (construct engine only). The planner
        # supplies the grouping semantically (e.g. analog vs digital vs RF);
        # the tag string itself is opaque, only equality matters.
        for ref, grp in (keepout_groups or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(grp).strip()
            if pc is not None and tag:
                pc.keepout_group = tag
        # Matched-pair keep-together tags: parts in the SAME group are pulled
        # adjacent even with no shared net (diff pair, current mirror, matched
        # array). Construct engine only.
        for ref, grp in (match_groups or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(grp).strip()
            if pc is not None and tag:
                pc.match_group = tag
        # Common-centroid sub-device roles: within a match_group, parts sharing
        # a role form one matched half (the 'A' transistors vs the 'B' ones of
        # a cross-quad / interdigitated array). Drives the two halves' centroids
        # to coincide so a process/thermal gradient cancels. Needs match_group
        # too -- a role with no group is inert.
        for ref, role in (match_roles or {}).items():
            pc = comp_by_ref.get(str(ref).strip())
            tag = str(role).strip()
            if pc is not None and tag:
                pc.match_role = tag

        def _net_weight(net_name: str) -> float:
            return crit_w if net_name.upper() in critical else 1.0
        net_members: dict[str, list[str]] = {}
        comps_conn = net_resp.get("components") if isinstance(net_resp, dict) else None
        for c in comps_conn or []:
            ref = str(c.get("designator", "")).strip()
            if not ref:
                continue
            for pin in c.get("pins") or []:
                net = str(pin.get("net", "")).strip()
                if not net or net.upper() in exclude:
                    continue
                members = net_members.setdefault(net, [])
                if ref not in members:
                    members.append(ref)

        place_nets: list[PlaceNet] = []
        for net, members in net_members.items():
            if len(members) < 2:
                continue
            if max_net_fanout and len(members) > max_net_fanout:
                continue
            place_nets.append(
                PlaceNet(tuple(members), name=net, weight=_net_weight(net))
            )

        # Pin geometry: one board-wide pad query, then a spatial join (pad
        # center -> smallest containing component bbox) + back-rotation to
        # recover rotation-0 local offsets. Needed for rotation
        # optimization AND -- crucially -- to derive the net graph when
        # there is no compiled schematic netlist (a PCB-only / synced-
        # placement board, where connectivity lives on the pads, not in a
        # schematic). Only top-side, orthogonally-placed parts are made
        # rotatable.
        pin_count = 0
        netgraph_from_pads = False
        if optimize_rotation or not net_members:
            pad_resp = await bridge.send_command_async(
                "generic.query_objects",
                {"object_type": "ePadObject", "properties": "X,Y,Net",
                 "scope": "active_doc", "filter": ""},
                timeout=120.0,
            )
            pads = pad_resp.get("objects") if isinstance(pad_resp, dict) else None
            bbox_list = [(ref, geom[ref]["bbox"]) for ref in geom]
            pins_by_ref: dict[str, list[PlacePin]] = {}
            pad_net_members: dict[str, list[str]] = {}
            for pad in pads or []:
                try:
                    px = float(pad.get("X"))
                    py = float(pad.get("Y"))
                except (TypeError, ValueError):
                    continue
                net = str(pad.get("Net", "")).strip()
                if not net or net.upper() in exclude:
                    continue
                owner = None
                owner_area = None
                for ref, (bx1, by1, bx2, by2) in bbox_list:
                    if bx1 <= px <= bx2 and by1 <= py <= by2:
                        area = (bx2 - bx1) * (by2 - by1)
                        if owner_area is None or area < owner_area:
                            owner_area = area
                            owner = ref
                if owner is None:
                    continue
                g = geom[owner]
                lx, ly = rotate_offset(px - g["cx"], py - g["cy"], -g["rot"])
                pins_by_ref.setdefault(owner, []).append(PlacePin(lx, ly, net))
                m = pad_net_members.setdefault(net, [])
                if owner not in m:
                    m.append(owner)
            if optimize_rotation:
                for ref, pins in pins_by_ref.items():
                    pc = comp_by_ref[ref]
                    pc.pins = tuple(pins)
                    pc.rotatable = (
                        pc.layer.lower().startswith("top")
                        and _is_orthogonal(geom[ref]["rot"])
                    )
                    pin_count += len(pins)
            # No schematic netlist -> build the net graph from PCB pad nets
            # so the spring placement (and rotation) actually optimize.
            if not net_members and pad_net_members:
                net_members = pad_net_members
                netgraph_from_pads = True
                place_nets = []
                for net, members in net_members.items():
                    if len(members) < 2:
                        continue
                    if max_net_fanout and len(members) > max_net_fanout:
                        continue
                    place_nets.append(
                        PlaceNet(tuple(members), name=net, weight=_net_weight(net))
                    )

        region_obj = BoardRegion(
            region_used["x1"], region_used["y1"],
            region_used["x2"], region_used["y2"],
        )

        engine_norm = str(engine or "refine").strip().lower()
        if engine_norm not in ("refine", "construct"):
            return {
                "error": "BAD_ENGINE",
                "reason": "engine must be 'refine' or 'construct'",
            }

        # Seed positions / rotations of the input, for before-metrics.
        in_pos = {ref: (g["cx"], g["cy"]) for ref, g in geom.items()}
        in_rot = {ref: g["rot"] for ref, g in geom.items()}

        if engine_norm == "construct":
            # From-scratch placement core (sizes, seeds, legalizes, polishes
            # a full multi-term objective). Imported lazily so the tool
            # module stays cheap to import.
            from ..design import pcb_placement as _construct

            rules = _construct.DesignRules(
                grid=float(grid_mils),
                component_clr=float(clearance_mils),
            )
            # Auto-group each crystal/resonator with its two load caps so the
            # keep-together term clusters the oscillator tight at the MCU's
            # crystal pins (critical for short, symmetric, low-noise traces).
            # Structural + naming-agnostic; an explicit planner match_group
            # always wins.
            for ref, grp in _construct._infer_crystal_groups(
                place_comps, place_nets
            ).items():
                pc = comp_by_ref.get(ref)
                if pc is not None and not getattr(pc, "match_group", ""):
                    pc.match_group = grp
            # Auto-group a switching regulator's switch-node parts (inductor +
            # catch diode / sync FET + bootstrap cap) so keep-together keeps the
            # high-di/dt loop compact -- the dominant EMI rule for any
            # buck/boost. Structural; an explicit planner match_group wins.
            for ref, grp in _construct._infer_switch_node_groups(
                place_comps, place_nets
            ).items():
                pc = comp_by_ref.get(ref)
                if pc is not None and not getattr(pc, "match_group", ""):
                    pc.match_group = grp
            cons_opts = _construct.ConstructOptions()
            n_restarts = max(1, int(restarts))
            if n_restarts > 1:
                # Several seeded restarts; keep the lowest-objective legal one.
                cres = _construct.construct_placement_best_of(
                    place_comps, place_nets, rules,
                    seeds=tuple(range(n_restarts)), base_opts=cons_opts,
                )
            else:
                cres = _construct.construct_placement(
                    place_comps, place_nets, rules, cons_opts
                )
            # Visual repair: tighten any keep-together cluster (crystal + load
            # caps, matched pair) the analytic objective left scattered. Reads
            # the perceptual compactness metric and relocates the cluster tight
            # against the IC it serves, gated to never regress the combined
            # analytic-plus-visual objective. A no-op when nothing is scattered.
            cres = _construct.tighten_match_clusters(
                place_comps, place_nets, rules, cres)
            # The construct engine sizes (and tightens) its own board; surface
            # that as the recommended outline -- the "best PCB size" answer.
            suggested_board = {
                "x1": round(cres.region.x1, 1), "y1": round(cres.region.y1, 1),
                "x2": round(cres.region.x2, 1), "y2": round(cres.region.y2, 1),
                "width": round(cres.region.width, 1),
                "height": round(cres.region.height, 1),
            }
            result_positions = {r: (c[0], c[1]) for r, c in cres.centroids.items()}
            result_rotations = dict(cres.rotations)
            result_rotated = {
                r: result_rotations[r]
                for r in result_rotations
                if abs(result_rotations.get(r, 0.0) - in_rot.get(r, 0.0)) > 1e-6
            }
            hpwl_before = hpwl(in_pos, place_nets)
            hpwl_after = hpwl(result_positions, place_nets)
            overlap_before = overlap_pair_count(
                place_comps, in_pos, float(clearance_mils), in_rot
            )
            overlap_after = overlap_pair_count(
                place_comps, result_positions, float(clearance_mils),
                result_rotations,
            )
            solver_notes = list(cres.notes)
        else:
            # The refine engine nudges the board's CURRENT positions inside the
            # given outline; it does not propose a new board size.
            suggested_board = None
            options = PlaceOptions(
                iterations=max(0, int(iterations)),
                grid_mils=float(grid_mils),
                clearance_mils=float(clearance_mils),
                reseed_grid=bool(reseed_grid),
                optimize_rotation=bool(optimize_rotation),
            )
            result = plan_placement(place_comps, place_nets, region_obj, options)
            result_positions = dict(result.positions)
            result_rotations = dict(result.rotations)
            result_rotated = dict(result.rotated)
            hpwl_before = result.hpwl_before
            hpwl_after = result.hpwl_after
            overlap_before = result.overlap_pairs_before
            overlap_after = result.overlap_pairs_after
            solver_notes = list(result.notes)

        # Full per-term objective report on the proposed layout. Computed
        # for both engines from the same pure-Python scorer so the caller
        # always sees the trade-off, not just a single HPWL number.
        objective_report = _build_objective_report(
            place_comps, result_positions, result_rotations,
            place_nets, region_obj, float(grid_mils), float(clearance_mils),
        )

        # Per-net wirelength diagnostic: the longest nets are the routing
        # risk, and the candidates the caller may want to mark critical and
        # re-place. Also echoes the achieved span of any flagged critical net.
        net_length_report = _build_net_length_report(
            place_comps, result_positions, result_rotations,
            place_nets, critical,
        )

        # Structural decoupling analysis: which cap decouples which IC and how
        # close it landed -- confirms decaps sit tight against their ICs.
        decoupling = _build_decoupling_report(
            place_comps, result_positions, result_rotations, place_nets,
        )

        # Ratsnest crossings: a routability / via-pressure indicator. The
        # signal figure excludes high-fanout rails (planes/pours carry no
        # signal via); the total is the conservative all-net count.
        ratsnest = _build_ratsnest_report(
            place_comps, result_positions, result_rotations, place_nets,
        )

        # Convert each solved (centroid, rotation) back to an Altium move.
        # Altium sets the origin (Comp.x/y) and rotates the body about it,
        # so new_origin = target_centroid - R(newRot) * C0, where C0 is
        # the centroid's offset from the origin at rotation 0. Emit a move
        # when the part shifted past half the snap grid OR was re-oriented.
        threshold = max(1.0, float(grid_mils) / 2.0)
        moves: list[dict[str, Any]] = []
        for ref, (ncx, ncy) in result_positions.items():
            comp = comp_by_ref.get(ref)
            if comp is None or comp.fixed:
                continue
            g = geom[ref]
            new_rot = float(result_rotations.get(ref, g["rot"]))
            rotated = ref in result_rotated
            c0x, c0y = g["c0"]
            r0x, r0y = rotate_offset(c0x, c0y, new_rot)
            new_ox = int(round(ncx - r0x))
            new_oy = int(round(ncy - r0y))
            old_ox = int(round(g["ox"]))
            old_oy = int(round(g["oy"]))
            moved_xy = (abs(new_ox - old_ox) >= threshold
                        or abs(new_oy - old_oy) >= threshold)
            if not moved_xy and not rotated:
                continue
            moves.append({
                "designator": ref,
                "from": {"x": old_ox, "y": old_oy, "rotation": g["rot"]},
                "to": {"x": new_ox, "y": new_oy,
                       "rotation": new_rot if rotated else None},
            })

        improvement = (
            round((hpwl_before - hpwl_after) / hpwl_before * 100.0, 2)
            if hpwl_before > 0 else 0.0
        )
        movable_count = sum(1 for c in place_comps if not c.fixed)
        rotated_count = sum(1 for m in moves if m["to"]["rotation"] is not None)
        summary: dict[str, Any] = {
            "dry_run": True,
            "engine": engine_norm,
            "component_count": len(place_comps),
            "movable_count": movable_count,
            "fixed_count": len(place_comps) - movable_count,
            "net_count": len(place_nets),
            "net_graph_source": "pcb_pads" if netgraph_from_pads else "schematic",
            "pin_count": pin_count,
            "hpwl_before": round(hpwl_before, 1),
            "hpwl_after": round(hpwl_after, 1),
            "hpwl_improvement_pct": improvement,
            "overlap_pairs_before": overlap_before,
            "overlap_pairs_after": overlap_after,
            "summary": _build_placement_summary(
                objective_report, ratsnest, decoupling, suggested_board),
            "objective_report": objective_report,
            "net_length_report": net_length_report,
            "ratsnest": ratsnest,
            "decoupling_report": decoupling,
            "suggested_board": suggested_board,
            "moved_count": len(moves),
            "rotated_count": rotated_count,
            "moves": moves,
            "region": region_used,
            "notes": solver_notes,
        }
        if auto_constraints:
            summary["auto_constraints"] = auto_constraints

        if apply and moves:
            # Pack as designator,x,y,rotation (empty rotation field leaves
            # the orientation unchanged).
            ops = []
            for m in moves:
                rot = m["to"]["rotation"]
                rot_str = "" if rot is None else str(rot)
                ops.append(
                    f"{m['designator']},{m['to']['x']},{m['to']['y']},{rot_str}"
                )
            apply_result = await bridge.send_command_async(
                "pcb.batch_move_components",
                {"moves": "|".join(ops)},
            )
            summary["dry_run"] = False
            summary["apply_result"] = apply_result
        elif apply and not moves:
            summary["apply_result"] = {"moves_applied": 0,
                                       "reason": "no moves to apply"}

        if render_png:
            try:
                from pathlib import Path
                from ..design.illustrate import placement_png
                out = Path(render_png)
                out.parent.mkdir(parents=True, exist_ok=True)
                title = (f"PCB placement ({engine_norm})  "
                         f"HPWL {objective_report.get('hpwl', 0.0):.0f}  "
                         f"legal={objective_report.get('legal')}")
                placement_png(place_comps, result_positions, region_obj,
                              place_nets, str(out), title=title,
                              rotations=result_rotations)
                summary["preview_png"] = str(out)
            except Exception as exc:  # rendering must never break the move data
                summary["preview_error"] = str(exc)

        return summary

    @mcp.tool()
    async def pcb_copy_component_placement(
        mapping: dict[str, str],
        include_designator: bool = True,
        include_comment: bool = True,
    ) -> dict[str, Any]:
        """Clone placement from source components onto destination components.

        Copies layer, X, Y and rotation, and optionally the designator
        and comment text placement, e.g. ``{"R1": "R11", "U1": "U2"}``.
        The position is copied as it is, so each destination lands ON its
        source: move the group afterwards. For a repeated channel,
        ``pcb_replicate_layout`` with ``move_components=True`` places the
        copy beside it.

        Args:
            mapping: ``{source_designator: dest_designator}``. Each
                source must already be placed somewhere; each dest gets
                overwritten with the source's placement.
            include_designator: Also copy designator-text placement
                (offset, rotation, size, layer, visibility). Default
                True.
            include_comment: Also copy comment-text placement. Default
                True.

        Returns:
            Dict with:
              - ``applied``: pairs that succeeded
              - ``failed``: pairs that failed (src/dst missing or apply
                exception)
              - ``items``: per-pair ``{src, dst, ok, error}``
        """
        if not mapping:
            return {"applied": 0, "failed": 0, "items": [],
                    "error": "mapping is empty"}
        pairs = "|".join(f"{s}={d}" for s, d in mapping.items())
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.copy_component_placement",
            {
                "mapping": pairs,
                "include_designator": "true" if include_designator else "false",
                "include_comment": "true" if include_comment else "false",
            },
        )

    @mcp.tool()
    async def pcb_replicate_layout(
        mapping: dict[str, str],
        nets: Optional[list[str]] = None,
        move_components: bool = False,
    ) -> dict[str, Any]:
        """Copy one channel's routing onto a matching channel.

        Copies the source group's tracks, arcs, vias, polygons, regions
        and fills onto the destination group, remapping each net to the
        matching destination net. One rigid transform comes from the
        FIRST mapping pair. Only nets internal to the source group are
        copied (every pad on the net belongs to a mapped part), so shared
        GND or power nets are left alone; ``nets`` overrides that.

        Put the first pair's destination where the copy goes. The other
        destination parts must already sit like the source, or pass
        ``move_components=True`` to place them;
        ``congruence_warnings`` counts those that don't. Refused
        (``ZERO_TRANSFORM``) while the first pair's parts share one
        position and rotation: the copy would land on the source.

        Args:
            mapping: ``{source_designator: dest_designator}``; include
                every part in the channel.
            nets: Source net names to copy instead of the internal ones.
            move_components: Also move the destination parts onto the
                transform (default False).

        Returns:
            ``copied``, ``net_assigned``, ``internal_nets``,
            ``shared_nets_skipped``, ``congruence_warnings``, ``notes``;
            ``pairs_not_found`` lists pairs left out because a part is not
            on the board.
        """
        if not mapping:
            return {"copied": 0, "error": "mapping is empty"}
        pairs = "|".join(f"{s}={d}" for s, d in mapping.items())
        args = {"mapping": pairs}
        if nets:
            args["nets"] = "|".join(nets)
        if move_components:
            args["move_components"] = "true"
        bridge = get_bridge()
        board = await bridge.send_command_async("pcb.get_components", {}, timeout=120.0)
        parts = {str(c.get("designator") or "").strip().casefold(): c
                 for c in board.get("components") or []}
        pairs_found = [(s, d, parts.get(str(s).strip().casefold()),
                        parts.get(str(d).strip().casefold()))
                       for s, d in mapping.items()]
        src, dst, src_part, dst_part = pairs_found[0]
        if src_part and dst_part and _same_place(src_part, dst_part):
            return {"copied": 0, "error": "ZERO_TRANSFORM", "reason":
                    f"{dst} is at the position and rotation of {src}, so the "
                    "copy would land on the source routing with other nets. "
                    f"Move {dst} to where the copy goes and pass "
                    "move_components=True; nothing was changed"}
        result = await bridge.send_command_async("pcb.replicate_layout", args)
        missing = [f"{s}={d}" for s, d, a, b in pairs_found if not (a and b)]
        if missing and isinstance(result, dict):
            result["pairs_not_found"] = missing
        return result

    @mcp.tool()
    async def pcb_filter_variant_components(
        variant_name: str,
        select: str = "not_fitted",
    ) -> dict[str, Any]:
        """Select a variant's components of one fitted-class on the board.

        Classifies every component under ``variant_name`` (fitted original /
        alternate / not fitted) and selects exactly the chosen class on the
        active PCB, deselecting the rest, e.g. so a variant's not-fitted
        parts stand out for review.

        Args:
            variant_name: The project variant to classify against.
            select: ``not_fitted`` (default), ``fitted_original``,
                ``alternate``, or ``all_fitted`` (fitted_original +
                alternate). Any other word is refused.

        Returns:
            {"variant", "select", "matched", "designators"}, or
            ``{"ok": False, "reason": ...}`` if ``select`` is not one of
            the four classes, in which case nothing is sent or selected.
        """
        if select not in FILTER_VARIANT_SELECT:
            return {
                "ok": False,
                "reason": (
                    f"select must be one of "
                    f"{', '.join(FILTER_VARIANT_SELECT)}, not "
                    f"{select!r}. Unknown values are not rejected by the "
                    "board handler: they fall through to not_fitted, and "
                    "the reply echoes the word you sent, so a typo would "
                    "select the opposite class and look like it worked."
                ),
            }
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.filter_variant_components",
            {"variant_name": variant_name, "select": select},
        )

    @mcp.tool()
    async def pcb_renumber_pads(
        order: str = "lr_tb",
        start: int = 1,
        increment: int = 1,
        prefix: str = "",
    ) -> dict[str, Any]:
        """Renumber the current PcbLib footprint's pads in spatial order.

        Pads are sorted by position and numbered in sequence; rows and
        columns are banded by a small tolerance so a grid numbers cleanly.
        A pad's position is its copper centre, not its origin, so a custom
        pad numbers where it is drawn.
        Acts on the active PCB library's current footprint.

        Args:
            order: ``lr_tb`` (default) numbers rows top-to-bottom,
                left-to-right within a row; ``tb_lr`` numbers columns
                left-to-right, top-to-bottom within a column.
            start: First designator number (default 1).
            increment: Step between successive pads (default 1).
            prefix: Optional string prefixed to each number (e.g. ``A`` ->
                ``A1``, ``A2``).

        Returns:
            {"renumbered", "order", "mapping": [{old, new}, ...]} or an error.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.renumber_pads",
            {
                "order": order,
                "start": str(start),
                "increment": str(increment),
                "prefix": prefix,
            },
        )

    @mcp.tool()
    async def pcb_copy_tracks_radial(
        center_x: float,
        center_y: float,
        count: int,
        angle_step: Optional[float] = None,
    ) -> dict[str, Any]:
        """Array the selected tracks/arcs/vias radially about a center point.

        Replicates the current selection ``count - 1`` more times, each rotated
        a further ``angle_step`` degrees about ``(center_x, center_y)``.
        Copies are added unselected so the source set stays put.

        Args:
            center_x: Rotation-center X in mils.
            center_y: Rotation-center Y in mils.
            count: Total instances including the original (>= 2).
            angle_step: Degrees between instances. Defaults to ``360 / count``
                (a full even ring).

        Returns:
            {"copied", "count", "angle_step"} or an error.
        """
        bridge = get_bridge()
        args: dict[str, Any] = {
            "center_x": str(center_x),
            "center_y": str(center_y),
            "count": str(count),
        }
        if angle_step is not None:
            args["angle_step"] = str(angle_step)
        return await bridge.send_command_async("pcb.copy_tracks_radial", args)

    @mcp.tool()
    async def pcb_scale(
        ratio: float,
        anchor: str = "selection_center",
    ) -> dict[str, Any]:
        """Scale the selected free primitives by a ratio about an anchor.

        Each coordinate maps ``P' = anchor + ratio*(P - anchor)`` and sizes
        scale by ``ratio``. Handles free tracks, arcs, vias, pads, fills and
        text. Primitives inside a component, dimension, or polygon are skipped
        (as are polygons/regions), so this scales free copper and artwork,
        not footprints.

        Args:
            ratio: Scale factor (> 0). ``0.95`` shrinks 5%, ``1.05`` grows 5%.
            anchor: ``selection_center`` (default), ``board_center``, or
                ``origin``.

        Returns:
            {"scaled", "skipped", "ratio", "anchor_x", "anchor_y"} or an error.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.scale", {"ratio": str(ratio), "anchor": anchor}
        )

    @mcp.tool()
    async def pcb_save_copy_as(
        target_path: str,
        source_path: str = "",
        backup: bool = True,
    ) -> dict[str, Any]:
        """Write the open board to another path, as File > Save Copy As.

        The target gets the board as it is in Altium, unsaved edits
        included; the open document keeps its path, project and modified
        state. An existing target is overwritten, after Altium saves it
        as ``<target>.bak`` with ``backup`` (default); a target open in
        Altium is refused. The copy joins no project.

        Args:
            target_path: Full path of the .PcbDoc to write.
            source_path: The open board to copy. Empty uses the focused
                board, or the only one open; several open with none
                focused is refused rather than guessed.
            backup: Keep the overwritten target as ``<target>.bak``.

        Returns:
            {"source", "target", "target_existed", "written",
            "open_board_path", "backup"} or an error. ``written`` is read
            from the target's file time, not assumed.
        """
        from pathlib import Path

        bridge = get_bridge()
        params = {"target_path": target_path}
        if source_path:
            params["board_path"] = source_path
        check = await bridge.send_command_async(
            "pcb.save_copy_as", {**params, "check_only": "true"})
        if not isinstance(check, dict) or "target_exists" not in check:
            return check
        if backup and check.get("target_exists"):
            params["backup_path"] = target_path + ".bak"
        # Altium will not write into a folder that does not exist, and said
        # only written:false. The folder is made, and the reply says so.
        folder = Path(target_path).parent
        created_folder = ""
        if not folder.is_dir():
            try:
                folder.mkdir(parents=True)
                created_folder = str(folder)
            except OSError as e:
                return {"success": False, "written": False,
                        "error": f"the folder {folder} does not exist and "
                                 f"could not be made: {e}. Nothing was written."}
        result = await bridge.send_command_async("pcb.save_copy_as", params)
        if isinstance(result, dict):
            result.setdefault("backup", "")
            if created_folder:
                result["created_folder"] = created_folder
        return result

    @mcp.tool()
    async def pcb_make_library(
        out_path: str = "",
        add_to_project: bool = False,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make a PCB library of every footprint on a board, and save it.

        Altium's Design > Make PCB Library, which runs with no dialog.
        Altium names the library after the board, with a digit added
        when that name is taken, and leaves an empty file of that name
        until it is saved; with ``out_path`` the library is saved there
        instead and that empty file is removed. The saved library is then
        closed, because until it is reopened its footprints read in the
        board's frame.

        Args:
            out_path: Full path of the .PcbLib to write. Empty keeps
                Altium's name beside the board. An existing file is
                refused.
            add_to_project: Add the library to the board's project.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``library`` (where it was saved), ``saved``, ``bytes``,
            ``footprint_count``, ``footprints``, ``made_as`` (Altium's
            name for it), ``added_to_project`` and ``closed``.
        """
        import os
        params: dict[str, Any] = {
            "add_to_project": "true" if add_to_project else "false"}
        if out_path:
            if not os.path.isabs(out_path) or not out_path.lower().endswith(".pcblib"):
                return {"ok": False, "reason": "out_path is a full path to a .PcbLib"}
            if os.path.exists(out_path):
                return {"ok": False, "reason": f"{out_path} exists; pick another name"}
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            params["out_path"] = out_path
        if board_path:
            params["board_path"] = board_path
        reply = await get_bridge().send_command_async(
            "pcb.make_library", params, timeout=300.0)
        if not isinstance(reply, dict) or "library" not in reply:
            return reply
        lib = reply["library"]
        reply["bytes"] = os.path.getsize(lib) if os.path.isfile(lib) else 0
        if reply.get("saved"):
            closed = await get_bridge().send_command_async(
                "application.close_document", {"file_path": lib}, timeout=60.0)
            reply["closed"] = bool(isinstance(closed, dict) and closed.get("closed"))
        made = reply.get("made_as") or ""
        # The empty file Altium leaves under its own name (measured on AD
        # 26.11) goes once the library is saved elsewhere.
        if (made and os.path.normcase(made) != os.path.normcase(lib)
                and os.path.isfile(made) and os.path.getsize(made) == 0):
            try:
                os.remove(made)
                reply["removed_empty_file"] = made
            except OSError:
                pass
        return reply

    @mcp.tool()
    async def pcb_get_pad_via_library(
        board_path: str = "",
        library_path: str = "",
    ) -> dict[str, Any]:
        """The pad and via templates a board holds, or a .PvLib holds.

        A board keeps its own pad/via library of the templates its pads
        and vias use. With ``library_path`` the .PvLib file is opened and
        read instead. Either way the installed pad/via libraries are
        listed too. Changes nothing.

        Args:
            board_path: The .PcbDoc. Defaults to the focused board.
            library_path: A .PvLib to read instead of a board.

        Returns:
            ``board_templates`` (or ``templates`` for a .PvLib)
            [{name, description, id, used_by}] and
            ``installed_libraries`` [{name, path, templates}].
        """
        params: dict[str, Any] = {}
        if library_path:
            if not library_path.lower().endswith(".pvlib"):
                return {"ok": False, "reason": "library_path is a .PvLib"}
            params["library_path"] = library_path
        elif board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async(
            "pcb.get_pad_via_library", params, timeout=120.0)

    @mcp.tool()
    async def pcb_add_pad_via_template(
        component: str = "",
        pad: str = "",
        x: Optional[float] = None,
        y: Optional[float] = None,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Make a pad or via template in the board's own pad/via library.

        From a pad (``component`` and ``pad``) or a via (``x``, ``y`` in
        mil from the board origin). Altium names the template from the
        object's shape and sizes, as "r55_60r14". The object itself is
        not linked to the template. Save the board to keep it.

        Args:
            component: Designator of the part that has the pad.
            pad: The pad's name on that part.
            x: A via's x, mil.
            y: A via's y, mil.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``templates_before``, ``templates_after`` and
            ``board_templates`` read back.
        """
        params: dict[str, Any] = {}
        if component or pad:
            if not (component and pad):
                return {"ok": False, "reason": "give both component and pad"}
            if x is not None or y is not None:
                return {"ok": False, "reason": "give a pad or a via position, not both"}
            params.update(component=component, pad=pad)
        else:
            if x is None or y is None:
                return {"ok": False, "reason": "give component and pad, or x and y of a via"}
            params.update(x=repr(float(x)), y=repr(float(y)))
        if board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async(
            "pcb.add_pad_via_template", params, timeout=120.0)

    @mcp.tool()
    async def pcb_make_pad_via_library(
        out_path: str,
        install: bool = False,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Write a board's pad and via templates to a new .PvLib file.

        A new pad/via library is made, each template of the board's own
        library is copied into it, and it is saved; Altium puts one
        default template in every new pad/via library, so that one is
        there too. The saved library is closed, and ``install`` then adds
        it to the installed pad/via libraries, read back from that list.

        Args:
            out_path: Full path of the .PvLib to write; an existing file
                is refused.
            install: Install the new library.
            board_path: The .PcbDoc. Defaults to the focused board.

        Returns:
            ``board_templates``, ``copied``, ``saved``, ``closed``,
            ``installed`` and ``templates`` (the new library's, read back).
        """
        import os
        if not out_path or not os.path.isabs(out_path) or not out_path.lower().endswith(".pvlib"):
            return {"ok": False, "reason": "out_path is a full path to a .PvLib"}
        if os.path.exists(out_path):
            return {"ok": False, "reason": f"{out_path} exists; pick another name"}
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        params: dict[str, Any] = {"out_path": out_path}
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        reply = await bridge.send_command_async(
            "pcb.make_pad_via_library", params, timeout=300.0)
        if not isinstance(reply, dict) or "saved" not in reply:
            return reply
        reply["installed"] = False
        if reply.get("saved"):
            # Closed first: installing the library Altium has just made
            # leaves the installed list without it, while the same file
            # installs once closed or reopened (measured on AD 26.11).
            closed = await bridge.send_command_async(
                "application.close_document", {"file_path": out_path}, timeout=60.0)
            reply["closed"] = bool(isinstance(closed, dict) and closed.get("closed"))
        if install and reply.get("saved"):
            # An install sent at once does not show in the installed list;
            # the same install a couple of seconds later does (measured on
            # AD 26.11), so it is repeated until the list has the file.
            import asyncio
            listing_params = ({"board_path": reply["board"]}
                              if reply.get("board") else {})
            for attempt in range(6):
                if attempt:
                    await asyncio.sleep(1.0)
                await bridge.send_command_async(
                    "library.install_library", {"library_path": out_path},
                    timeout=120.0)
                listing = await bridge.send_command_async(
                    "pcb.get_pad_via_library", listing_params, timeout=120.0)
                paths = [os.path.normcase(lib.get("path", ""))
                         for lib in (listing.get("installed_libraries") or [])
                         ] if isinstance(listing, dict) else []
                if os.path.normcase(out_path) in paths:
                    reply["installed"] = True
                    break
        return reply

    @mcp.tool()
    async def pcb_apply_geometry_map(
        map_path: str,
        board_path: str,
        tolerance_mil: float = 0.01,
        angle_tolerance_deg: float = 1e-4,
        dry_run: bool = False,
        repour: bool = True,
        region_shape: str = "rebuild",
        kinds: str = "",
        layer: str = "",
        nets: str = "",
        selected: bool = False,
        name: str = "",
        bounds: str = "",
    ) -> dict[str, Any]:
        """Move and reshape thousands of free primitives in ONE pass, from a
        JSON map of each object's CURRENT geometry and its new one.

        Use it past a few hundred objects, where obj_modify with items is
        slow.
        Each entry is matched to exactly one object within the tolerance;
        none, several, or one object named twice is reported, never
        guessed, and an object changed since the dump is left alone. Free
        primitives only (not in a component, pour or dimension): move
        components with pcb_move_components.

        The map (mils, absolute board coordinates)::

            {"tracks":   [{"layer", "width", "key": [x1,y1,x2,y2],
                           "new": [x1,y1,x2,y2], "new_width"?}],
             "arcs":     [{"layer", "width", "key": [cx,cy,r,start,end],
                           "new": [cx,cy,r,start,end], "new_width"?}],
             "vias":     [{"key": [x,y], "new": [x,y]}],
             "texts":    [{"layer", "key": [x,y,text], "new": [x,y,text?]}],
             "fills":    [{"layer", "key": [x1,y1,x2,y2], "new": [...]}],
             "regions":  [{"layer", "key": {"n", "first": [x,y], "holes"},
                           "contour": [[x,y],...], "holes": [[[x,y],...],...]}],
             "polygons": [{"layer", "key_first": [vx,vy], "segments": [seg]}],
             "board_outline": [seg] or {"segments": [seg]},
             "delete":   [{"kind": "track"|"arc", "layer", "width", "key"}
                          | {"kind": "region", "layer", "key": {"n", "first", "holes"}}
                          | {"kind": "via", "key": [x,y]}
                          | {"kind": "polygon", "layer", "key_first": [vx,vy]}],
             "create":   [{"kind": "track"|"arc", "layer", "width",
                           "geom": [x1,y1,x2,y2] | [cx,cy,r,start,end],
                           "net"?, "keepout"? (default true on KeepOutLayer), "stub"?}
                          | {"kind": "region", "layer", "contour": [[x,y],...],
                           "net"?, "teardrop"?, "keepout"?}
                          | {"kind": "via", "x", "y", "size", "hole", "net"?}
                          | {"kind": "polygon", "layer", "contour": [[x,y],...],
                           "net"?, "name"?, "order"?, "pour_over"? (true)}]}

        A seg is {"kind": 0, "vx", "vy"} (line) or {"kind": 1, "vx", "vy",
        "cx", "cy", "r", "sa", "ea"} (arc). Track ends match in either
        order. A region's outline and holes are replaced whole: any
        number of holes, each of any vertex count. Polygons match by layer and
        first vertex. A repour also deletes free regions lying in the pour,
        teardrops included, so create those after the last repour. ``components`` entries
        are counted and ignored. A delete is matched like a move (an
        object both moved and deleted is refused). Identical objects need
        one identical entry per copy; fewer entries than copies is
        ambiguous and deletes none. Creates are free, on
        the layer named, each with an optional ``net``; a net the board
        lacks creates nothing and is listed in ``apply.create_refused``
        with the map ``entry``. A via is a through via. A polygon pour is made but NOT poured: pour many
        with pcb_repour_polygons afterwards (small ones first); ``order``
        sets its pour index (``pour_order_off`` counts any that did not
        take). Copper fills that are rotated or not rectangular are best
        sent as regions. A created region takes, with ``teardrop``,
        Altium's teardrop flag. This is the bulk copper create: one file,
        one transaction. A value past +/-214,748 mil (an arc's
        centre plus radius included) stops the whole apply before anything
        is sent, since Altium's coordinates cannot hold it; ``out_of_range``
        counts them per kind. Draw a near-straight arc as a line.

        Args:
            map_path: The JSON map.
            board_path: The .PcbDoc to change (required; refused unless
                that file is the board Altium opens).
            tolerance_mil: Allowed distance per coordinate and width.
            angle_tolerance_deg: The same for arc angles, modulo 360.
            dry_run: Dump and match only. Run this first.
            repour: Repour each reshaped polygon. False leaves pours for
                pcb_repour_polygons (small ones first, big hatched once).
            region_shape: For regions that carry shape segments (what
                Altium draws): "rebuild" (default) rewrites them from the
                new outline; "clear" drops them; "keep" leaves the OLD
                shape on screen.
            kinds: Dump only these kinds, comma-separated (track, arc,
                via, text, fill, region, polygon); empty is every kind.
                A map that edits one layer's tracks need not have the
                whole board dumped first.
            layer: Dump only these layers, comma-separated (any layer
                name, Mechanical17 and up included); empty is every layer.
                The apply pass walks the same kinds and layers, so
                entries outside them are unmatched, never applied
                elsewhere.
            nets: Dump only objects on these nets, comma-separated (an
                object with no net is left out).
            selected: Dump only selected objects.
            name: Dump only polygons of this name (exact, or a prefix
                ending in ``*``); other kinds are not affected.
            bounds: Dump only objects whose box touches this area,
                ``"x1,y1,x2,y2"``.
            nets, selected, name and bounds only decide what is written
            of the walk: the ordinals still count every walked object, so
            the apply pass needs nothing for them.

        Returns:
            {"board", "dry_run", "match": {kind: {entries, matched,
            unmatched, ambiguous, refused, samples?}}, "apply": {applied,
            stale, missing, region_readback_off, track_arc_readback_off,
            region_bbox_off, region_shapes_changed, deleted, created,
            create_failed, create_readback_off, teardrops_created,
            by_kind}}. Any nonzero ``*_off`` means something did not read
            back as written (a track's or arc's ends, radius or width
            included); ``by_kind.O.open`` 1 means the
            outline's closing vertex did not read back on its first. A dry run keyed on the new
            geometry shows what landed.
        """
        import codecs
        import locale
        from pathlib import Path

        from ..atomicfile import replace_with_retry
        from ..geometry_map import build_edits, parse_dump

        try:
            geometry_map = json.loads(Path(map_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            return {"success": False, "error": f"could not read the map: {e}"}
        if not isinstance(geometry_map, dict):
            return {"success": False, "error": "the map must be a JSON object"}
        from ..layout import staircase
        new_tracks = [
            {"x1": c["geom"][0], "y1": c["geom"][1], "x2": c["geom"][2], "y2": c["geom"][3],
             "width": c.get("width", 10), "layer": c.get("layer", ""), "net": c.get("net", ""),
             "stub": c.get("stub", False)}
            for c in geometry_map.get("create") or []
            if isinstance(c, dict) and c.get("kind") == "track"
            and isinstance(c.get("geom"), list) and len(c["geom"]) == 4
            and str(c.get("net") or "").strip()]
        stairs = staircase.find(new_tracks)
        if stairs["staircase_count"]:
            return staircase.refusal(stairs, "The map's create list")
        shorts = staircase.short(new_tracks)
        if shorts["short_track_count"]:
            return staircase.short_refusal(shorts, "The map's create list")

        bridge = get_bridge()
        workspace = Path(bridge.config.workspace_dir)
        from ..layout.track_batch import geometry_job
        try:
            with geometry_job(workspace, board_path, keep=False) as job:
                dump_path = job / "geometry_dump.tsv"
                dump_params = {"out_path": str(dump_path), "board_path": board_path}
                if kinds.strip():
                    dump_params["kinds"] = kinds.strip()
                if layer.strip():
                    dump_params["layer"] = layer.strip()
                if nets.strip():
                    dump_params["nets"] = nets.strip()
                if selected:
                    dump_params["selected"] = "true"
                if name.strip():
                    dump_params["name"] = name.strip()
                if bounds.strip():
                    dump_params["bounds"] = bounds.strip()
                dumped = await bridge.send_command_async(
                    "pcb.dump_free_primitives", dump_params,
                    timeout=_GEOMETRY_MAP_TIMEOUT)
                if not isinstance(dumped, dict) or "tracks" not in dumped:
                    return dumped
                # TStringList.SaveToFile writes the ANSI code page.
                dump = parse_dump(dump_path.read_text(
                    encoding=locale.getpreferredencoding(False), errors="replace"))

                lines, match = build_edits(geometry_map, dump, tolerance_mil,
                                           angle_tolerance_deg)
                result: dict[str, Any] = {"board": dumped.get("board", ""),
                                          "dry_run": dry_run, "dumped": dumped,
                                          "match": match}
                if dry_run or not lines:
                    return result
                # One value Altium cannot hold means the map is wrong somewhere, and
                # applying the rest can leave a board half changed: the deletes of
                # an outline whose replacement was refused.
                out_of_range = {kind: rep["out_of_range"] for kind, rep in match.items()
                                if isinstance(rep, dict) and rep.get("out_of_range")}
                if out_of_range:
                    result["success"] = False
                    result["error"] = (
                        "nothing applied: the map holds values outside Altium's "
                        "coordinate range (+/-214,748 mil), listed in match[kind]."
                        "samples. Fix them (draw a near-straight arc as a line) and "
                        "run again.")
                    result["out_of_range"] = out_of_range
                    return result

                edits_path = job / "geometry_edits.tsv"
                tmp = edits_path.with_suffix(".tmp")
                # The mark is what makes LoadFromStream read UTF-8, for a new text.
                tmp.write_bytes(codecs.BOM_UTF8 + ("\n".join(lines) + "\n").encode("utf-8"))
                replace_with_retry(str(tmp), edits_path)
                apply_params = {"in_path": str(edits_path), "board_path": board_path,
                                "region_shape": region_shape}
                if not repour:
                    apply_params["repour"] = "false"
                result["apply"] = await bridge.send_command_async(
                    "pcb.apply_free_primitives", apply_params,
                    timeout=_GEOMETRY_MAP_TIMEOUT)
                # Each refused create named by its entry in the map, not its line.
                order = (match.get("create") or {}).get("line_entries") or []
                applied = result["apply"]
                if isinstance(applied, dict) and applied.get("create_refused"):
                    for item in applied["create_refused"]:
                        n = item.get("create")
                        if isinstance(n, int) and 0 <= n < len(order):
                            item["entry"] = order[n]
                return result
        except (BlockingIOError, ValueError) as exc:
            return {"success": False, "error": str(exc)}

    @mcp.tool()
    async def pcb_tidy_tracks(
        board_path: str,
        nets: Optional[list[str]] = None,
        layers: Optional[list[str]] = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Lay the board's free tracks again as the shortest clean 45/90 runs.

        Each run between fixed points (pads, vias, arcs, junctions, width
        changes) becomes the shortest octilinear path that turns 90 degrees
        or less, leaves and enters a surface pad from its centre along a pad
        axis, crosses no other pad of its net, keeps every join it had, and
        clears every other net, the board edge and keep-outs by the board's
        rules. A run is changed only when it gets shorter, or as short with
        fewer bends. The board's pcb_route_brief holds too: its areas,
        spacings and barriers, and each net's region and keep-outs. Footprint tracks and arcs are left as they are. Altium's
        own Gloss is pcb_gloss.

        Args:
            board_path: The .PcbDoc; refused if another board is focused.
            nets: Only these nets (default every net).
            layers: Only these copper layers (default every signal layer).
            dry_run: Work out and match the changes without writing them.

        Returns:
            ``gloss`` (runs, relaid, length and bends before and after,
            nets), ``removed`` and ``added`` track counts, and ``map``:
            what matched on the board and, when written, what was applied.
        """
        import asyncio
        import json

        from ..config import get_config
        from ..layout.read_altium import WrongBoard, read_live_board
        from ..layout.route.gloss import gloss

        try:
            board = await asyncio.to_thread(read_live_board, board_path)
        except WrongBoard as exc:
            return {"error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - reported to the caller
            return {"error": f"board read failed: {exc}"}
        # The board's routing brief holds here as it does for the router:
        # its spacings, barriers and areas, and each net's region and
        # keep-outs.
        from ..layout.route import brief as brief_mod
        brief = brief_mod.load(board_path)
        fences = {n: (e.region, e.keep_out) for n, e in brief.of.items()
                  if e.region or e.keep_out}
        before = list(board.tracks)
        report = await asyncio.to_thread(
            gloss, board, None, nets, layers, spacing=brief.spacing_pairs(board),
            barriers=brief.barrier_sides(board), areas=brief.areas, fences=fences)
        now = {id(t) for t in board.tracks}
        was = {id(t) for t in before}
        removed = [t for t in before if id(t) not in now]
        added = [t for t in board.tracks if id(t) not in was]
        told = report.as_dict()
        # A whole board's net names are a long list: the count and the first few.
        told["net_count"] = len(told["nets"])
        told["nets"] = told["nets"][:25]
        out: dict[str, Any] = {"gloss": told, "removed": len(removed),
                               "added": len(added)}
        if not removed:
            return {**out, "dry_run": dry_run}
        from ..layout.staircase import landed_stubs
        stubs = landed_stubs(added, board.pads, board.vias)
        create_rows = []
        for idx, t in enumerate(added):
            row: dict[str, Any] = {
                "kind": "track", "layer": t.layer, "width": t.width,
                "geom": [t.x1, t.y1, t.x2, t.y2], "net": t.net}
            if idx in stubs:
                row["stub"] = True
            create_rows.append(row)
        geometry_map = {
            "delete": [{"kind": "track", "layer": t.layer, "width": t.width,
                        "key": [t.x1, t.y1, t.x2, t.y2]} for t in removed],
            "create": create_rows}
        map_path = get_config().workspace_dir / "tidy_tracks_map.json"
        map_path.write_text(json.dumps(geometry_map), encoding="utf-8")
        out["map"] = _map_summary(await pcb_apply_geometry_map(
            map_path=str(map_path), board_path=board_path, kinds="track",
            dry_run=dry_run, repour=False))
        return out

    @mcp.tool()
    async def pcb_place_stitching_vias(
        net: str,
        x1_mils: float = 0,
        y1_mils: float = 0,
        x2_mils: float = 0,
        y2_mils: float = 0,
        spacing_mils: float = 50,
        via_size_mils: float = 30,
        via_hole_mils: float = 14,
        clearance_mils: float = 10,
        dry_run: bool = True,
        within_board: bool = True,
        edge_clearance_mils: float = 30,
        avoid_parts: bool = True,
    ) -> dict[str, Any]:
        """Place a grid of stitching vias on a named net.

        The grid covers the rectangle, or the whole board when no
        rectangle is given. With ``within_board`` (default) only grid
        points inside the board outline, at least ``edge_clearance_mils``
        from its edge, are tried, so a round or flanged board gets vias
        only on the board; the same distance is kept from a cutout in the
        board. A point is skipped when any pad or via (any
        net: no via in a pad), a part's 3D body (``avoid_parts``), a
        track, arc, fill or solid region of another net, or a keep-out
        lies within ``via_size_mils/2 + clearance_mils``; the rest get a
        through via on the net. Solid poured copper does not block: repour
        after placing. Dry run by default: check ``placed`` and
        ``skipped``, then call again with ``dry_run=False``.

        Args:
            net: Target net (must already exist on the board).
            x1_mils, y1_mils, x2_mils, y2_mils: Inclusive rectangle for
                the grid; all zero (default) uses the board's extent.
            spacing_mils: Grid spacing (default 50).
            via_size_mils: Via pad diameter (default 30).
            via_hole_mils: Via drill diameter (default 14).
            clearance_mils: Min gap to a blocking primitive (default 10).
            dry_run: When True (default), only count would-be
                placements without mutating the board.
            within_board: Keep to the board outline (default True).
            edge_clearance_mils: Minimum distance from a via centre to
                the board edge or a cutout when ``within_board``
                (default 30).
            avoid_parts: Keep out from under every part's 3D body
                (default True). False stitches under bodies too, as under
                a QFN's thermal area.

        Returns:
            Dict with ``{net, dry_run, placed, skipped, spacing_mils,
            clearance_mils}``, plus ``outside_board`` (grid points left
            out, those in a cutout too). ``cutouts_unread``: why the
            cutouts could not be read; look for vias in them.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "net": net,
            "x1_mils": _mils(x1_mils),
            "y1_mils": _mils(y1_mils),
            "x2_mils": _mils(x2_mils),
            "y2_mils": _mils(y2_mils),
            "spacing_mils": _mils(spacing_mils),
            "via_size_mils": _mils(via_size_mils),
            "via_hole_mils": _mils(via_hole_mils),
            "clearance_mils": _mils(clearance_mils),
            "dry_run": "true" if dry_run else "false",
            "avoid_parts": "1" if avoid_parts else "0",
        }
        no_rect = not any((x1_mils, y1_mils, x2_mils, y2_mils))
        outside = 0
        cutouts_unread = ""
        if within_board or no_rect:
            outline = await bridge.send_command_async("pcb.get_board_outline", {})
            ring = _outline_ring(outline)
            if not ring:
                return {"success": False,
                        "error": "the board outline could not be read",
                        "outline": outline}
            if no_rect:
                xs = [p[0] for p in ring]
                ys = [p[1] for p in ring]
                x1_mils, y1_mils, x2_mils, y2_mils = min(xs), min(ys), max(xs), max(ys)
            grid = _grid_points(x1_mils, y1_mils, x2_mils, y2_mils, spacing_mils)
            inside = ([p for p in grid if _inside_ring(p, ring, edge_clearance_mils)]
                      if within_board else grid)
            if within_board:
                from ..layout.read_altium import read_cutouts
                try:
                    cutouts = await read_cutouts(bridge, ring)
                except Exception as exc:  # noqa: BLE001 - said in the reply
                    cutouts, cutouts_unread = [], str(exc) or type(exc).__name__
                # A cutout's edge is an edge of the board too.
                inside = [p for p in inside
                          if not any(_near_ring(p, c, edge_clearance_mils) for c in cutouts)]
            outside = len(grid) - len(inside)
            if not inside:
                return {"net": net, "dry_run": dry_run, "placed": 0, "skipped": 0,
                        "outside_board": outside,
                        "note": "no grid point lies inside the board"}
            params["points"] = ";".join(f"{x},{y}" for x, y in inside)
        result = await bridge.send_command_async(
            "pcb.place_stitching_vias", params, timeout=120.0)
        if isinstance(result, dict):
            result["outside_board"] = outside
            if cutouts_unread:
                result["cutouts_unread"] = cutouts_unread
        return result

    # The calculators live in their own module; registered here so they
    # keep their place in the listing.
    from .pcb_calc import _register_calculators
    _register_calculators(mcp)

    @mcp.tool()
    async def pcb_add_testpoints_for_net_class(
        net_class: str,
        type: str = "smd",
        pad_size_mils: float = 40,
        hole_size_mils: float = 20,
        fab_top: bool = False,
        fab_bottom: bool = False,
        assy_top: bool = True,
        assy_bottom: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """For each net in a netclass with no testpoint yet, place a pad
        with the net and testpoint flags, in a row above the board, to be
        moved into place.

        A net counts as covered when any pad or via on it carries any of
        the four testpoint flags; ``force`` places anyway.

        Args:
            net_class: Netclass name to scan.
            type: ``"smd"`` (top-layer SMD pad, no hole) or
                ``"through_hole"`` (multi-layer pad with drill).
            pad_size_mils: Outer pad size in mils. Default 40.
            hole_size_mils: Drill diameter, only used for through-hole
                testpoints. Default 20.
            fab_top: Set ``IsTestpoint_Top`` (top-side bed-of-nails).
            fab_bottom: Set ``IsTestpoint_Bottom``.
            assy_top: Set ``IsAssyTestpoint_Top`` (top-side assembly
                probe). Default True.
            assy_bottom: Set ``IsAssyTestpoint_Bottom``.
            force: Ignore existing testpoint coverage and always
                place a new pad.

        Returns:
            Dict with ``{net_class, type, placed, skipped_already_covered,
            placed_nets[], skipped_nets[]}``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.add_testpoints_for_net_class",
            {
                "net_class": net_class,
                "type": type,
                "pad_size_mils": _mils(pad_size_mils),
                "hole_size_mils": _mils(hole_size_mils),
                "fab_top": "true" if fab_top else "false",
                "fab_bottom": "true" if fab_bottom else "false",
                "assy_top": "true" if assy_top else "false",
                "assy_bottom": "true" if assy_bottom else "false",
                "force": "true" if force else "false",
            },
            timeout=60.0,
        )

    @mcp.tool()
    async def pcb_apply_dnp_paste_exclusion(
        designators: Optional[list[str]] = None,
        restore: bool = False,
        dry_run: bool = False,
        use_current_variant: bool = False,
    ) -> dict[str, Any]:
        """Suppress stencil paste on Not-Fitted (DNP) components, so no
        paste lands on empty pads. Each surface pad gets a paste expansion
        of minus its larger size; through-hole pads are skipped.

        Apply with no ``designators`` uses the current variant's
        Not-Fitted list. Restore the same list you applied: restore
        refuses without ``designators``, because restoring from a
        different variant would silently leave a fitted part without
        paste. Pass back the ``items`` the apply returned.

        Args:
            designators: Components to treat (apply default: the current
                variant's Not-Fitted list; required for restore).
            restore: Remove the override so the design rules apply again.
            dry_run: Report what would change, change nothing (use first).
            use_current_variant: Let a restore with no designators use the
                current variant (you own that choice).

        Returns:
            ``restored``, ``components_requested`` vs
            ``components_matched``, ``pads_changed``,
            ``pads_skipped_through_hole``, ``items``; a dry run gives
            ``designators`` and ``source``; a refused restore, or a
            variant whose parts could not be checked, gives
            {"ok": False, "reason"} and touches nothing.
        """
        bridge = get_bridge()

        source = "explicit"
        variant = ""
        names = [str(d).strip() for d in (designators or []) if str(d).strip()]

        # Refuse BEFORE asking the bridge anything. A restore that
        # resolves from whatever variant happens to be open is the one
        # way this tool can leave a fitted part with no paste, and the
        # result is indistinguishable from success.
        if restore and not names and not use_current_variant:
            return {
                "ok": False,
                "reason": (
                    "restore needs the designators that were excluded. "
                    "Resolving them from the variant open right now "
                    "would restore the wrong components if the variant "
                    "changed since the apply, leaving a fitted part "
                    "with no stencil aperture. Pass the designators "
                    "from the apply reply's 'items', or set "
                    "use_current_variant=True to accept that risk "
                    "deliberately."
                ),
            }

        if not names:
            source = "variant_not_fitted"
            found = await bridge.send_command_async(
                "audit.variant_not_fitted", {})
            items = (found or {}).get("items") or []
            names = [str(i.get("designator", "")).strip()
                     for i in items if isinstance(i, dict)]
            names = [n for n in names if n]
            variant = str((found or {}).get("variant", ""))
            if not names and variant and (found or {}).get("checked") == 0:
                # The audit answers an empty list when it had no compiled
                # component to look at, the same list as a full build.
                return {
                    "ok": False,
                    "source": source,
                    "variant": variant,
                    "reason": f"no component could be checked against variant "
                              f"{variant!r}, so its Not-Fitted parts are not "
                              "known and nothing was changed. Compile the "
                              "project (proj_compile) and call again, or pass "
                              "the designators",
                }
            if not names:
                return {
                    "ok": True,
                    "components_matched": 0,
                    "pads_changed": 0,
                    "source": source,
                    "variant": variant,
                    "note": "no Not-Fitted components in the current "
                            "variant; nothing to exclude" if variant else
                            "Altium named no current variant, and no component "
                            "is Not-Fitted without one; nothing to exclude",
                }

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "restore": restore,
                "source": source,
                "variant": variant,
                "designators": names,
                "note": "nothing was changed; re-run with dry_run=False "
                        "to apply",
            }

        # The designator list rides ONE field, so a designator containing
        # the separator would silently split into two names and treat a
        # component nobody asked for. This used to STRIP the separator,
        # which prevents the split but can produce a DIFFERENT valid
        # name: 'R|1' became 'R1', a real component, whose paste this
        # tool then changes. Refusing tells the caller what happened.
        bad = [n for n in names if "|" in payload_safe(n)]
        if bad:
            return {"ok": False, "reason":
                    f"designators {bad} contain '|', which is the "
                    "wire-format separator; stripping it could target a "
                    "different real component, so the call is refused"}
        safe = [s for s in (payload_safe(n) for n in names) if s]
        result = await bridge.send_command_async(
            "pcb.apply_dnp_paste_exclusion",
            {
                "designators": "|".join(safe),
                "restore": "true" if restore else "false",
            },
        )
        # Report WHERE the list came from. An apply and a later restore
        # that resolved against different variants is the failure mode
        # that leaves a fitted part with no paste, and without these two
        # keys the two replies are indistinguishable.
        if isinstance(result, dict):
            result.setdefault("source", source)
            if variant:
                result.setdefault("variant", variant)
        return result

    @mcp.tool()
    async def pcb_make_paste_grid(
        designator: str,
        pad_name: str,
        min_grid_size_mils: float = 15,
        min_gap_mils: float = 5,
        min_coverage_pct: float = 60.0,
    ) -> dict[str, Any]:
        """Split one pad's solder-paste opening into a regular grid of
        smaller fills, typically for a QFN/DFN exposed pad. Use the
        stencil pattern from the IC's datasheet when it gives one;
        this tool only does a regular grid.

        Args:
            designator: Component designator, e.g. ``"U5"``.
            pad_name: Pad name on that component. Check the footprint
                for an exposed pad's name.
            min_grid_size_mils: Starting block size; raised in 5-mil
                steps until coverage is met.
            min_gap_mils: Minimum gap between blocks.
            min_coverage_pct: Target paste coverage, % of pad area.

        Returns:
            ``{designator, pad_name, grid_x, grid_y, grid_size_mils,
            gap_x_mils, gap_y_mils, fills_placed, coverage_pct}``. The
            pad's own paste opening is suppressed with a manual
            negative paste-mask expansion before the fills go down.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.make_paste_grid",
            {
                "designator": designator,
                "pad_name": pad_name,
                "min_grid_size_mils": _mils(min_grid_size_mils),
                "min_gap_mils": _mils(min_gap_mils),
                "min_coverage_pct": str(float(min_coverage_pct)),
            },
            timeout=30.0,
        )

    @mcp.tool()
    async def pcb_get_differential_pairs() -> dict[str, Any]:
        """Enumerate every ``IPCB_DifferentialPair`` on the active PCB
        and report each pair's two halves with length skew.

        Compare ``skew_mils`` with the limit in the interface's own
        specification or the part's datasheet. One row per pair:
          - ``name``: pair name (e.g. ``"USB_DATA"`` if the SCH had
            ``.DiffPair`` directives ``USB_DATA_P`` / ``USB_DATA_N``)
          - ``positive_net`` / ``negative_net``: the two member nets
          - ``pos_length_mils`` / ``neg_length_mils``: summed track +
            arc length for each half (signal layers only)
          - ``skew_mils``: absolute difference
          - ``both_routed``: false means a half is unrouted and the
            lengths mean little

        Returns:
            Dict with ``{count, pairs: [...]}``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.get_differential_pairs", {}, timeout=30.0,
        )

    @mcp.tool()
    async def pcb_clear_source_footprint_library(
        designator_filter: list[str] | None = None,
    ) -> dict[str, Any]:
        """Clear ``Comp.SourceFootprintLibrary`` on board components.

        A component remembers the library it came from, so after that
        library is renamed or moved, updates fail with "library not
        found". Clearing it makes Altium re-match by name from the
        Available Libraries: install the new library, run this, then the
        ECO.

        Args:
            designator_filter: Restrict to these designators
                (e.g. ``["U1", "U5"]``). ``None`` / empty clears all
                components on the board. Match is case-sensitive
                whole-string.

        Returns:
            Dict with ``{total, cleared}``. ``total`` counts components
            inspected after filter; ``cleared`` counts ones that
            actually had a non-empty SourceFootprintLibrary cleared.
        """
        bridge = get_bridge()
        params: dict[str, str] = {}
        if designator_filter:
            # A '|' inside a designator splits into two filter entries,
            # and a fragment like 'R1' matches a real component whose
            # library pin this tool then clears. Refuse rather than
            # strip.
            bad = [d for d in designator_filter if "|" in str(d)]
            if bad:
                return {"ok": False, "reason":
                        f"designators {bad} contain '|', which is the "
                        "wire-format separator; fragments could match "
                        "other components, so the call is refused"}
            params["designator_filter"] = "|".join(
                str(d) for d in designator_filter)
        return await bridge.send_command_async(
            "pcb.clear_source_footprint_library", params, timeout=30.0,
        )

    @mcp.tool()
    async def pcb_update_footprints_from_library(
        designators: list[str],
        library_path: str = "",
        board_path: str = "",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Refresh placed parts from their edited PcbLib, with no ECO.

        For a footprint fixed in its library (silk, pads, 3D body) when
        the project ECO would also propose every other difference. Each
        part is replaced by a
        fresh copy from the library that keeps its side, rotation,
        position, designator and comment text as placed, locked state,
        pad nets by pad name, user component classes, and its schematic
        link (SourceUniqueId and SourceHierarchicalPath, which
        multi-channel designs match on).

        A part is replaced only when the library holds its pattern and
        every pad that carried a net exists on the new footprint;
        otherwise it is left as it was and the reason is given. Routed
        copper is not touched, so check connectivity where pads moved.

        The part's PARAMETERS (LCSC number, manufacturer and the rest) are
        NOT carried over. Run proj_sync_pcb after a refresh, before writing
        a BOM from the board; pcb_component_parameters reads them.

        Args:
            designators: The parts to refresh, e.g. ``["C12", "J3"]``.
            library_path: The .PcbLib to load from. Empty uses each
                part's own SourceFootprintLibrary; for an integrated
                library that is its source .PcbLib, found beside it or up
                to three folders above (an IntLib is never opened: Altium
                asks to install or extract it).
            board_path: Focus this .PcbDoc first. Omit for the board in
                front.
            dry_run: Report what would be refreshed and change nothing.

        Returns:
            ``updated``, ``failed`` and per part ``ok``, ``pattern``,
            ``library``, ``pads_before``/``pads_after``, ``nets_bound``
            and a ``reason`` when it was left alone.
            ``component_classes_not_restored`` lists any class a part did
            not go back into, as "C12: Power".
        """
        bad = [d for d in designators if "|" in str(d) or not str(d).strip()]
        if not designators or bad:
            return {"ok": False, "reason": (
                "give one or more designators, none empty or containing "
                f"'|', the wire-format separator: {bad}")}
        import os

        bridge = get_bridge()
        if board_path:
            focused = await bridge.send_command_async(
                "pcb.focus_board", {"board_path": board_path})
            if not (focused or {}).get("focused", True):
                return {"ok": False, "reason": "could not focus that board",
                        "focus": focused}
        names = [str(d).strip() for d in designators]
        plan = await bridge.send_command_async(
            "pcb.update_footprints_from_library",
            {"designators": "|".join(names), "library_path": library_path,
             "dry_run": "true"}, timeout=120.0)
        if not isinstance(plan, dict) or "items" not in plan:
            return plan
        board = plan.get("board") or board_path

        # LoadFromLibrary does not fail on a library that lacks the
        # pattern. MEASURED: pointed at a .PcbLib that does not exist, it
        # loaded the footprint from elsewhere, most likely the board's own
        # copy, and the part "refreshed" to exactly what it was. So each
        # library is checked to exist and to hold the pattern first.
        held: dict[str, set] = {}
        refused: list[dict[str, Any]] = []
        passing: list[str] = []
        library_of: dict[str, str] = {}
        plan_items: dict[str, dict] = {}
        for item in plan["items"]:
            if not item.get("ok"):
                refused.append(item)
                continue
            lib = item.get("library") or ""
            # A part can name its library without a folder: look beside
            # the board, where a project keeps its own libraries.
            if lib and not os.path.isabs(lib) and board:
                beside = os.path.join(os.path.dirname(str(board)), lib)
                if os.path.isfile(beside):
                    lib = beside
            source = source_pcblib(lib)
            if source is None:
                refused.append({**item, "ok": False, "reason": (
                    f"{lib!r} is an integrated library and no source .PcbLib of "
                    "that name was found beside it; opening it would ask to "
                    "install or extract it, so pass library_path=<its .PcbLib>")})
                continue
            if source != lib:
                item = {**item, "integrated_library": lib}
            if source != item.get("library"):
                item = {**item, "library": source}
            lib = source
            if not os.path.isfile(lib):
                refused.append({**item, "ok": False, "reason": (
                    f"{lib!r} is not a library file on disk, so the "
                    "footprint would come from elsewhere; pass library_path")})
                continue
            if lib not in held:
                listing = await bridge.send_command_async(
                    "library.get_footprints", {"library_path": lib})
                held[lib] = {str(f.get("name", "")).upper()
                             for f in (listing or {}).get("footprints", [])}
            if str(item.get("pattern", "")).upper() not in held[lib]:
                refused.append({**item, "ok": False, "reason": (
                    f"{item.get('pattern')} is not in {lib}")})
                continue
            passing.append(item["designator"])
            library_of[item["designator"]] = lib
            plan_items[item["designator"]] = item
        if held and board:
            await bridge.send_command_async(
                "pcb.focus_board", {"board_path": board})

        if dry_run or not passing:
            items = [plan_items[d] for d in passing] + refused
            return {"updated": 0, "would_update": len(passing),
                    "failed": len(refused), "dry_run": dry_run,
                    "board": board, "items": items}
        # One call per library, always a .PcbLib: the handler loads every
        # part it is given from one library_path, and a part's own source
        # can be an IntLib, which Altium asks to install or extract.
        groups: dict[str, list[str]] = {}
        for d in passing:
            groups.setdefault(library_of[d], []).append(d)
        done: dict[str, Any] = {"updated": 0, "failed": 0, "items": [], "board": board,
                                "component_classes_not_restored": []}
        for lib, names_in in groups.items():
            reply = await bridge.send_command_async(
                "pcb.update_footprints_from_library",
                {"designators": "|".join(names_in), "library_path": lib,
                 "dry_run": "false"}, timeout=300.0)
            if not isinstance(reply, dict) or "items" not in reply:
                return reply
            done["updated"] += reply.get("updated", 0)
            done["failed"] += reply.get("failed", 0)
            done["items"] += reply["items"]
            done["component_classes_not_restored"] += reply.get(
                "component_classes_not_restored") or []
            for key in ("board", "note", "warnings"):
                if key in reply and key != "board":
                    done.setdefault(key, reply[key])
        if any(i.get("ok") for i in done["items"]):
            done["next_step"] = (
                "the refreshed parts lost their parameters: run proj_sync_pcb "
                "to bring them back from the schematic")
        done["items"] += refused
        done["failed"] += len(refused)
        return done

    @mcp.tool()
    async def pcb_get_fab_stats() -> dict[str, Any]:
        """DFM (Design For Manufacturing) summary -- the numbers fab
        houses ask for on their quote forms.

        One IPC call returns:
          - ``board_width_mm``, ``board_height_mm``, ``board_area_mm2``
          - ``num_copper_layers``
          - ``vias_total``, ``vias_through``, ``vias_blind``,
            ``vias_buried``
          - ``pads_plated``, ``pads_unplated``, ``pads_slotted``
          - ``min_annular_ring_mils`` (plated holes, vias and pads)
          - ``min_track_width_mils`` (all copper layers)
          - ``smallest_hole_mils``, ``largest_hole_mils``,
            ``distinct_hole_count``

        Compare them with the chosen fab's published capabilities
        (``design_load_fab_profile``). Aspect ratio is not included; it
        needs ``pcb_get_layer_stackup``.

        Returns:
            Dict with all keys above. All linear measurements use the
            stated unit suffix (``_mm`` vs ``_mils``).
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.get_fab_stats", {})

    @mcp.tool()
    async def pcb_lock_net_routing(
        nets: list[str],
        lock: bool,
        lock_components: bool = False,
    ) -> dict[str, Any]:
        """Lock or unlock track / arc / via primitives on a list of nets.

        Locked objects stay put when "Protect Locked Objects" is on in the
        PCB preferences.

        Args:
            nets: Net names to lock / unlock (e.g. ``["VCC", "GND",
                "CLK_24M"]``). Case-sensitive.
            lock: True to lock (sets Moveable=False), False to unlock.
            lock_components: Also lock any component with a pad on a
                matched net. Default False.

        Returns:
            Dict with:
              - ``locked``: True / False mirror of the input
              - ``matched_primitives``: track + arc + via objects whose
                net matched
              - ``updated_primitives``: how many actually changed state
              - ``matched_components``: components touched (only filled
                when ``lock_components=True``)
              - ``updated_components``: components whose Moveable flipped
        """
        if not nets:
            return {"ok": False, "reason": "nets list is empty"}
        # A '|' inside a net name splits into two names, and net-name
        # fragments ('VCC', 'GND') are the most likely of all fragments
        # to match real objects; this tool then flips their Moveable
        # state. Refuse rather than strip.
        bad = [n for n in nets if "|" in str(n)]
        if bad:
            return {"ok": False, "reason":
                    f"net names {bad} contain '|', which is the "
                    "wire-format separator; fragments could match other "
                    "nets, so the call is refused"}
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.lock_net_routing",
            {
                "nets": "|".join(str(n) for n in nets),
                "lock": "true" if lock else "false",
                "lock_components": "true" if lock_components else "false",
            },
        )

    @mcp.tool()
    async def pcb_set_text_visibility(
        designators: bool | None = None,
        comments: bool | None = None,
        filter: list[str] | None = None,
    ) -> dict[str, Any]:
        """Bulk-toggle component designator and / or comment visibility.

        Args:
            designators: If True/False, set ``Component.NameOn`` for
                matched components. ``None`` leaves designator visibility
                alone.
            comments: If True/False, set ``Component.CommentOn``. ``None``
                leaves comment visibility alone.
            filter: Restrict to these designator names (e.g. ``["U1",
                "U2", "C5"]``). ``None`` applies to every component.
                Match is case-sensitive whole-string.

        At least one of ``designators`` / ``comments`` must be supplied.

        Returns:
            Dict with:
              - ``matched``: components inspected (after filter)
              - ``updated_names``: components whose NameOn flipped
              - ``updated_comments``: components whose CommentOn flipped
        """
        if designators is None and comments is None:
            return {"ok": False,
                    "reason": ("supply at least one of designators / "
                               "comments")}
        bridge = get_bridge()
        params: dict[str, str] = {}
        if designators is not None:
            params["designators"] = "true" if designators else "false"
        if comments is not None:
            params["comments"] = "true" if comments else "false"
        if filter:
            params["filter"] = "|".join(str(d) for d in filter)
        return await bridge.send_command_async(
            "pcb.set_text_visibility", params,
        )

    @mcp.tool()
    async def pcb_set_text_style(
        height_mils: float | None = None,
        stroke_mils: float | None = None,
        designators: list[str] | None = None,
        which: str = "designator",
    ) -> dict[str, Any]:
        """Set the height and stroke width of component designators or comments.

        Stroke text has a height and a stroke width only; the characters
        scale with the height (0.8 mm / 0.1 mm is ``height_mils=31.5,
        stroke_mils=3.94``).

        For free texts use ``obj_modify`` on ``eTextObject`` with
        ``Height`` and ``StrokeWidth`` (filter ``IsDesignator=false``).

        Args:
            height_mils: Text height in mils. ``None`` leaves it.
            stroke_mils: Stroke width in mils. ``None`` leaves it.
            designators: Only these components (e.g. ``["U1", "R5"]``).
                ``None`` applies to every component.
            which: ``"designator"`` (default), ``"comment"`` or ``"both"``.

        At least one of ``height_mils`` / ``stroke_mils`` must be given.

        Returns:
            Dict with ``matched`` components, ``changed`` and ``failed``
            texts, ``not_found`` designators, and ``texts``: each one's
            height and stroke as read back after the write. ``success``
            is false when any text did not take or a designator was not
            found.
        """
        if height_mils is None and stroke_mils is None:
            return {"ok": False,
                    "reason": "give height_mils, stroke_mils or both"}
        if which not in ("designator", "comment", "both"):
            return {"ok": False,
                    "reason": 'which is "designator", "comment" or "both"'}
        for name, val in (("height_mils", height_mils),
                          ("stroke_mils", stroke_mils)):
            if val is not None and not val > 0:
                return {"ok": False, "reason": f"{name} must be above zero"}
        bad = [d for d in designators or [] if "|" in str(d)]
        if bad:
            return {"ok": False,
                    "reason": f"a designator cannot contain |: {bad[0]}"}
        bridge = get_bridge()
        params: dict[str, str] = {"which": which}
        if height_mils is not None:
            params["height_mils"] = str(float(height_mils))
        if stroke_mils is not None:
            params["stroke_mils"] = str(float(stroke_mils))
        if designators:
            params["designators"] = "|".join(str(d) for d in designators)
        return await bridge.send_command_async("pcb.set_text_style", params)

    @mcp.tool()
    async def pcb_check_placement_collision(
        designator: str,
        x: float,
        y: float,
        rotation: Optional[float] = None,
        margin_mils: float = 0,
    ) -> dict[str, Any]:
        """Check, without moving it, whether a component at (x, y[,
        rotation]) would overlap another component on the same side.
        Use before ``pcb_move_components`` on a populated board.

        Bounding boxes only: a non-quarter rotation reuses the current
        box, and courtyards and pad clearances are not checked (use DRC).

        Args:
            designator: Component to test.
            x, y: Proposed reference point in mils.
            rotation: Proposed rotation; default the current one.
            margin_mils: Extra clearance; at 0, touching boxes collide.

        Returns:
            ``{designator, proposed: {x, y, rotation, bbox, margin_mils},
            clear, colliding_count, colliding: [{designator, bbox}]}``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "designator": designator,
            "x": _mils(x),
            "y": _mils(y),
            "margin_mils": _mils(margin_mils),
        }
        if rotation is not None:
            params["rotation"] = str(rotation)
        return await bridge.send_command_async(
            "pcb.check_placement_collision", params,
        )

    @mcp.tool()
    async def pcb_get_trace_lengths(
        net: str = "",
    ) -> dict[str, Any]:
        """Get total routed track length per net on the active PCB.

        Sums the tracks and arcs on signal layers for each net, leaving
        out pour hatching. Useful for length matching analysis and
        checking differential pair balance.

        Args:
            net: Optional net name filter. If provided, only returns the
                 length for that specific net. Empty = all nets.

        Returns:
            Dictionary with "trace_lengths" array (each with net name and
            length_mils) and "net_count"
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        result = await bridge.send_command_async("pcb.get_trace_lengths", params)
        return result

    @mcp.tool()
    async def pcb_get_layer_stackup() -> dict[str, Any]:
        """Get the full PCB layer stackup information.

        Returns copper layers with thickness, dielectric type/height/constant,
        and board name.

        Returns:
            Dictionary with "layers" array (each with name, order,
            copper_thickness_mils, dielectric_type, dielectric_height_mils,
            dielectric_constant), "layer_count", and "board_name". The
            dielectric is everything down to the next copper when
            ``dielectrics_from`` is given: dielectric_plies says how many
            layers it sums and dielectric_materials of what, when several.
        """
        from ..bridge.stackup import layer_stackup
        return await layer_stackup(get_bridge())

    @mcp.tool()
    async def pcb_get_impedance_profiles() -> dict[str, Any]:
        """Read the impedance profiles in the active board's Layer Stack Manager.

        Altium's field-solver figures: per profile and layer, the trace
        width (and pair gap) it chose, the impedance it calculated and its
        error from the target.

        Returns:
            ``profile_count``, ``read_errors`` (fields this build would
            not report) and ``profiles``: each with ``name``,
            ``target_ohms``, ``tolerance``, ``differential`` and
            ``layers``: ``layer``, ``stack`` (a rigid-flex board has one
            stack per kind of board region, each with its own lines),
            ``enabled``, ``trace_width_mils``, ``diff_pair_gap_mils``,
            ``calculated_impedance_ohms``, ``impedance_error``,
            ``etch_factor``, ``propagation_speed``, ``line_type`` and the
            ``top_reference`` / ``bottom_reference`` layers. A board with
            no profiles returns an empty list. Stack names, line types and
            references come from the Layer Stack Manager's model; when it
            cannot be read (below AD 22) rows keep only ``stack_index``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_impedance_profiles", {})
        if isinstance(result, dict) and result.get("profiles"):
            stacks, why = await _stack_model(bridge)
            if stacks is None:
                result["stacks_note"] = why
            else:
                impedance_by_stack(result["profiles"], stacks)
        return result

    @mcp.tool()
    async def pcb_render_png(path: str, dpi: int = 300, side: str = "top",
                             config_type: str = "", config: str = "") -> dict[str, Any]:
        """Draw the board as Altium itself draws it, into a PNG file.

        Altium's own renderer, so the picture is the board as the editor
        shows it (layers, colours, the view configuration), not a redraw
        from read-back data like ``pcb_render_svg``.

        Args:
            path: Full path of the .png to write.
            dpi: 25 to 2400 (default 300).
            side: ``top`` or ``bottom``.
            config_type, config: A view configuration to draw with; empty
                uses the board's current one.

        Returns:
            ``written`` (a new file is there), ``size_bytes``,
            ``return_code`` (Altium's) and ``problem``.
        """
        import os
        if not path or not os.path.isabs(path) or not path.lower().endswith(".png"):
            return {"ok": False, "reason": "path must be a full path to a .png"}
        if side not in ("top", "bottom"):
            return {"ok": False, "reason": "side is top or bottom"}
        if not 25 <= int(dpi) <= 2400:
            return {"ok": False, "reason": "dpi must be 25 to 2400"}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = await get_bridge().send_command_async("pcb.render_png", {
            "path": path, "dpi": str(int(dpi)), "side": side,
            "config_type": config_type, "config": config}, timeout=300.0)
        if isinstance(out, dict):
            out["size_bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        return out

    @mcp.tool()
    async def pcb_save_board_text(path: str, format: str = "json") -> dict[str, Any]:
        """Write the whole board to a JSON or ASCII text file, for diffs.

        Altium's own text form of the board, written to a separate file:
        the board document is not saved, renamed or marked changed
        (``board_name_kept`` confirms it). Two dumps of the same board
        compare line by line, which a binary PcbDoc does not.

        Args:
            path: Full path of the file to write; never the board itself.
            format: ``json`` or ``ascii``.
        """
        import os
        format = (format or "").lower()
        if format not in ("json", "ascii"):
            return {"ok": False, "reason": "format is json or ascii"}
        if not path or not os.path.isabs(path):
            return {"ok": False, "reason": "path must be a full path"}
        if path.lower().endswith((".pcbdoc", ".pcblib")):
            return {"ok": False, "reason": "path must not be an Altium document"}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        out = await get_bridge().send_command_async(
            "pcb.save_board_text", {"path": path, "format": format}, timeout=300.0)
        if isinstance(out, dict):
            out["size_bytes"] = os.path.getsize(path) if os.path.isfile(path) else 0
        return out

    @mcp.tool()
    async def pcb_net_figures(nets: Optional[list[str]] = None,
                              limit: int = 500) -> dict[str, Any]:
        """Altium's own figures for each net: lengths, delays, vias and pads.

        ``routed_length_mils`` (the copper laid), ``signal_length_mils``
        (pad to pad, as Altium measures it for length matching),
        ``delay_total`` and ``signal_delay`` (Altium's propagation
        figures), ``vias``, ``pads`` and ``in_differential_pair``.

        Check ``complete`` before comparing lengths. A false value can mean
        missing names (``missing_nets``), truncation (``limit_hit``) or
        unavailable measurements (``read_errors``, also counted per row).
        For a filter, ``nets_requested`` counts distinct names and
        ``limited_nets`` lists matches omitted by the limit.
        The reply lists repeated names in ``duplicate_requests`` and
        rows with unavailable measurements in ``read_error_nets``.

        Args:
            nets: Exact names, case insensitive. Internal spaces matter.
                Omit or pass [] for all nets. Commas are unsupported.
            limit: Positive maximum number of rows (default 500).
        """
        if limit < 1:
            return {"ok": False, "reason": "limit must be positive"}
        params = {"limit": str(int(limit))}
        if nets:
            names = [n.strip() for n in nets if n.strip()]
            if not names or any("," in name for name in names):
                return {"ok": False, "reason": "Supply nonblank net names without commas"}
            params["nets"] = ",".join(names)
        out = await get_bridge().send_command_async("pcb.net_figures", params, timeout=180.0)
        if isinstance(out, dict) and "nets" in out and "complete" not in out:
            out["complete"] = False
            out["coverage_warning"] = (
                "The running Altium script cannot verify net coverage. "
                "Reload the updated script before relying on these measurements."
            )
        return out

    @mcp.tool()
    async def pcb_clear_guides() -> dict[str, Any]:
        """Remove every placement guide and snap point from the active board.

        Altium's SDK lets scripts delete guides but not add them; add
        them in the editor.
        """
        return await get_bridge().send_command_async("pcb.guides", {"action": "delete_all"})

    @mcp.tool()
    async def pcb_local_grid(action: str, x: float = 0, y: float = 0, name: str = "",
                             step_x: Optional[float] = None, step_y: Optional[float] = None,
                             rotation: Optional[float] = None,
                             angular_step: Optional[float] = None,
                             radial_step: Optional[float] = None,
                             min_radius: Optional[float] = None,
                             max_radius: Optional[float] = None,
                             start_angle: Optional[float] = None,
                             end_angle: Optional[float] = None,
                             width: Optional[float] = None,
                             height: Optional[float] = None) -> dict[str, Any]:
        """Add a cartesian or polar grid for one area, list or delete grids, or read the grid at a point.

        A polar grid places parts on circles and spokes about a centre, as
        on a round board; a cartesian grid can be rotated. A local grid
        wins over the board grid in its area.

        Args:
            action: ``add_cartesian``, ``add_polar``, ``at`` (the grid that
                applies at x, y), ``list`` (every grid), ``delete`` (the
                grids named ``name``) or ``delete_all`` (every user grid).
            x, y: The grid origin (the centre of a polar grid), absolute.
            name: The grid's name. A new grid is stored with its kind at
                the end, _cart or _pol; list and delete take the name with
                or without it. A grid without the tag (made in Altium) is
                listed with kind unknown and without steps or extent.
            step_x, step_y, rotation: Cartesian steps and its angle.
            width, height: How far a cartesian grid reaches from its
                origin in each direction (one quadrant's size).
            angular_step, radial_step, min_radius, max_radius,
            start_angle, end_angle: Polar angles in degrees, the step and
                radii as lengths.
        """
        actions = ("add_cartesian", "add_polar", "at", "list", "delete", "delete_all")
        if action not in actions:
            return {"ok": False, "reason": f"action is {', '.join(actions)}"}
        if action == "delete" and not name.strip():
            return {"ok": False, "reason": "delete needs the grid's name; list names them"}
        params = {"action": action, "x": str(x), "y": str(y), "name": name}
        for key, value in (("step_x", step_x), ("step_y", step_y), ("rotation", rotation),
                           ("width", width), ("height", height),
                           ("angular_step", angular_step), ("radial_step", radial_step),
                           ("min_radius", min_radius), ("max_radius", max_radius),
                           ("start_angle", start_angle), ("end_angle", end_angle)):
            if value is not None:
                params[key] = str(value)
        return await get_bridge().send_command_async("pcb.local_grid", params)

    @mcp.tool()
    async def pcb_plane_state() -> dict[str, Any]:
        """For each internal plane layer, whether Altium holds it poured."""
        return await get_bridge().send_command_async("pcb.plane_state", {})

    @mcp.tool()
    async def pcb_hole_symbols(show: bool, symbol_size: float = 50,
                               symbol_type: int = 0, layer_pair: int = 0) -> dict[str, Any]:
        """Show or hide the drill symbols Altium draws on every hole.

        Args:
            show: True draws them, False removes them.
            symbol_size: Symbol size in mils (default 50).
            symbol_type: Altium's symbol style code (default 0).
            layer_pair: Which drill pair's holes (index, default 0).
        """
        return await get_bridge().send_command_async("pcb.hole_symbols", {
            "show": "true" if show else "false", "symbol_size": str(symbol_size),
            "symbol_type": str(int(symbol_type)), "layer_pair": str(int(layer_pair))})

    @mcp.tool()
    async def pcb_object_outline(expansion: float = 0, layer: str = "",
                                 limit: int = 200) -> dict[str, Any]:
        """The outline of each SELECTED board object, grown by a clearance.

        Altium's own outline of the object's copper on one layer: a pad or
        via by its shape there, a track or arc with its round ends, text by
        its strokes, a region or pour by its edge. Grown by ``expansion``
        it is the area a clearance of that size keeps free, ready to place
        as a keepout or cutout region. Select the objects first with
        obj_select. Arcs come back as short straight segments.

        Args:
            expansion: Mils to grow each outline by (negative shrinks).
            layer: Layer to take the outline on. Empty: each object's own
                layer, top copper for a through-hole pad or via.
            limit: The most objects to return (default 200).

        Returns:
            ``expansion``, ``selected``, ``listed``, ``failed``,
            ``truncated`` and ``objects``, each with ``kind``, ``layer``,
            ``outlines`` and ``holes`` (point lists in mils),
            ``area_sqmils`` and ``problem`` (empty when it worked).
            NOTHING_SELECTED when no object is selected.
        """
        if limit < 1:
            return {"ok": False, "reason": "limit is 1 or more"}
        params = {"expansion": str(expansion), "limit": str(int(limit))}
        if layer.strip():
            params["layer"] = layer.strip()
        return await get_bridge().send_command_async("pcb.object_outline", params)

    @mcp.tool()
    async def pcb_component_parameters(designator: str, action: str = "list",
                                       name: str = "", value: str = "",
                                       group: str = "own") -> dict[str, Any]:
        """Read, set, add or remove the parameters a placed part carries on the board.

        These are the board-side parameters of the part (as in its
        Properties panel on the PCB), not the schematic's. They come from
        the schematic and the library when the board is updated, so treat
        them as read-only: an update from the schematic can put them back.
        ``add`` only creates a new parameter; it never changes one.

        Args:
            designator: The part.
            action: ``list``, ``set`` (name and value), ``add`` (name and
                value; refused with EXISTS when the name is already there
                in any group) or ``remove`` (name).
            group: Which parameters ``list`` reads. ``own`` (default): the
                part's own parameters, from its schematic symbol and
                library component. ``system``: the ones Altium keeps for
                itself, such as Component.VaultGUID, ItemGUID and
                RevisionGUID. ``footprint``: those of the footprint.
                ``all``: every group, each row naming its ``group``.
                ``set``, ``add`` and ``remove`` act on ``own`` only.

        Returns:
            ``parameters`` as they now read (each with ``name``, ``value``
            and ``group``), ``read_back`` (the value of ``name`` after the
            change) and ``done``.
        """
        if action not in ("list", "set", "add", "remove"):
            return {"ok": False, "reason": "action is list, set, add or remove"}
        if group not in ("own", "system", "footprint", "all"):
            return {"ok": False, "reason": "group is own, system, footprint or all"}
        if action != "list" and group != "own":
            return {"ok": False, "reason": "group is for list only; set, add and remove "
                                           "act on the part's own parameters"}
        if action != "list" and not name:
            return {"ok": False, "reason": "name is required to set, add or remove"}
        return await get_bridge().send_command_async("pcb.component_parameters", {
            "designator": designator, "action": action, "name": name, "value": value,
            "group": group})

    @mcp.tool()
    async def pcb_place_simple_body(shape: str, x: float, y: float, radius: float,
                                    height: float = 0, standoff: float = 0,
                                    layer: str = "Mechanical1", side: str = "top",
                                    color: Optional[int] = None,
                                    identifier: str = "") -> dict[str, Any]:
        """Place a cylinder or sphere 3D body on the board, with no STEP file.

        Altium's own model factory makes the shape: enough for an
        electrolytic can, an LED dome, a standoff or a clearance check.

        Args:
            shape: ``cylinder`` or ``sphere``.
            x, y: The centre, absolute mils.
            radius: Mils.
            height: Mils, for a cylinder.
            standoff: Height above the board, mils.
            layer: The mechanical layer the body sits on.
            side: ``top`` or ``bottom``.
            color: BGR colour as an integer; grey when omitted.
            identifier: A name to find the body by later.
        """
        if shape not in ("cylinder", "sphere"):
            return {"ok": False, "reason": "shape is cylinder or sphere"}
        if radius <= 0 or (shape == "cylinder" and height <= 0):
            return {"ok": False, "reason": "radius (and height for a cylinder) must be above 0"}
        if side not in ("top", "bottom"):
            return {"ok": False, "reason": "side is top or bottom"}
        params = {"shape": shape, "x": str(x), "y": str(y), "radius": str(radius),
                  "height": str(height), "standoff": str(standoff), "layer": layer,
                  "side": side, "identifier": identifier}
        if color is not None:
            params["color"] = str(int(color))
        return await get_bridge().send_command_async("pcb.place_simple_body", params)

    @mcp.tool()
    async def pcb_file_info() -> dict[str, Any]:
        """The file format version the board was last saved in, and its id."""
        return await get_bridge().send_command_async("pcb.file_info", {})

    @mcp.tool()
    async def pcb_export_stackup_csv(output_path: str = "") -> dict[str, Any]:
        """Write the layer stackup to a conventional fab CSV report.

        Fetches the structured stackup (``pcb_get_layer_stackup``) and writes
        it as the board-house stackup table: one row per physical layer,
        copper and dielectric interleaved top-to-bottom, thickness in mil and
        mm, dielectric constant where it applies. Columns: index, layer, type,
        material, thickness_mil, thickness_mm, dielectric_constant.

        Args:
            output_path: Destination .csv file. Defaults to
                ``workspace/<board>_stackup.csv``.

        Returns:
            {"output_path", "rows", "layer_count", "total_thickness_mils"} or
            an error dict if the board / stackup could not be read.
        """
        from pathlib import Path

        from ..config import get_config
        from ..export.stackup_csv import (
            format_stackup_csv,
            stackup_total_thickness_mils,
        )

        bridge = get_bridge()
        from ..bridge.stackup import layer_stackup
        stackup = await layer_stackup(bridge)
        if not isinstance(stackup, dict) or "layers" not in stackup:
            return {"success": False,
                    "error": "could not read layer stackup (open a .PcbDoc)"}

        csv_text = format_stackup_csv(stackup)
        if output_path:
            out = Path(output_path)
        else:
            board = str(stackup.get("board_name") or "board").strip() or "board"
            safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in board)
            out = get_config().workspace_dir / f"{safe}_stackup.csv"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(csv_text, encoding="utf-8")

        # rows = data rows (exclude the header line).
        rows = max(0, csv_text.count("\n") - 1)
        return {
            "success": True,
            "output_path": str(out),
            "rows": rows,
            "layer_count": stackup.get("layer_count", len(stackup.get("layers") or [])),
            "total_thickness_mils": round(stackup_total_thickness_mils(stackup), 3),
        }

    @mcp.tool()
    async def pcb_add_layer(layer: str, above: str = "", below: str = "",
                            reopen: bool = True) -> dict[str, Any]:
        """Insert a copper layer into the PCB layer stack, then save and
        reopen the board so every via counts on the new layer.

        Valid names include MidLayer1..MidLayer30 (signal layers) and
        InternalPlane1..InternalPlane16 (power / ground planes). Top / Bottom
        are always present, they cannot be added; a layer already in the
        stack is refused (ALREADY_IN_STACK) and nothing is saved. With ``above`` or
        ``below`` (a layer already in the stack) it goes in at that place;
        otherwise Altium chooses.

        This saves the board, with every change made to it so far. A via
        placed since the board was opened does not count on a layer added
        after it was opened until the board is loaded again, and a pour
        there that removes dead copper stays empty. ``reopen=False`` adds
        the layer without saving: vias loaded with the board count at
        once, the others after a save and reopen (``note``).

        Args:
            layer: Layer name, e.g. "MidLayer1", "InternalPlane1"
            above: Put it directly above this layer.
            below: Put it directly below this layer.
            reopen: Save, close and reopen the board after the insert.

        Returns:
            ``layer`` and ``stack_order``, the copper layers top down;
            ``vias_refreshed``: free vias taken off the board and added
            back (a via in a component is left, ``vias_in_components``);
            ``reopened`` with ``saved``. ``reopened`` false carries
            ``reopen_stage`` and ``reopen_reason`` (a board never saved to
            a file is one) and the ``note``: the layer is in, the board
            is as it was left.
        """
        import os
        from ..bridge.reopen import save_close_reopen

        if above.strip() and below.strip():
            return {"ok": False, "reason": "give above or below, not both"}
        params: dict[str, Any] = {"layer": layer}
        if above.strip():
            params["above"] = above.strip()
        if below.strip():
            params["below"] = below.strip()
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.add_layer", params)
        if not reopen or not (isinstance(result, dict) and result.get("success")):
            return result
        path = str(result.get("file_path") or "")
        if not os.path.isfile(path):
            return {**result, "reopened": False, "reopen_stage": "save",
                    "reopen_reason": "the board is not saved to a file yet"}
        done = await save_close_reopen(bridge, path)
        if not done["ok"]:
            return {**result, "reopened": False, "saved": done["saved"],
                    "reopen_stage": done.get("stage"),
                    "reopen_reason": done.get("reason") or done.get("close")}
        out = {k: v for k, v in result.items() if k != "note"}
        return {**out, "saved": True, "reopened": True}

    @mcp.tool()
    async def pcb_move_layer(
        layer: str, direction: str, steps: int = 1, alone: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Move a layer up or down the board's layer stack.

        Moves it one or more places and writes the new order into the board.

        This is the Layer Stack Manager's own intelligent move: the layer
        swaps with its neighbour of the same kind (copper with copper) and
        the dielectrics between them go with it. Objects stay on their
        layers, so the routing on a moved layer moves with it. A move that
        would leave the stack is refused; the moves done before it stay.

        On a symmetric stack the move is mirrored on the opposite half
        (moving L2 down also swaps the matching layers near the bottom),
        unless ``alone`` is set: symmetry is then switched off for the move
        and asked back on afterwards. Altium keeps a stack marked symmetric
        only when it is: after a move alone that leaves it lopsided it
        stays non-symmetric (``symmetric_after``).

        The move goes through the Layer Stack Manager's own copy of the
        stack and writes that copy into the board. Once a board carries
        that copy, script writes to the board's stack (pcb_set_dielectric,
        pcb_modify_layer, a rebuild) do not reach it, and a move would put
        the old values back. So the two are compared first and the move is
        refused while they disagree (``out_of_step``, as
        pcb_layer_stack_manager reports it; pcb_sync_stack_manager brings
        them in step); ``force`` moves anyway.

        Args:
            layer: The layer's name as the stack shows it, e.g. "Layer 2".
            direction: "up" or "down".
            steps: How many places, 1 to 64.
            alone: Move only this layer on a symmetric stack.
            force: Move even when the Layer Stack Manager disagrees with
                the board's stack (its values are then written back).

        Returns:
            ``layer``, ``direction``, ``steps_requested``, ``steps_done``,
            ``refused`` (the next move was refused), ``symmetric`` (the
            stack was symmetric), ``alone``, ``mirrored`` (the opposite
            layers moved too), ``symmetric_after``, ``order_before`` /
            ``order_after`` (the board's copper layers top down) and
            ``stack``; refused for disagreement: ``out_of_step``.
        """
        if not layer.strip():
            return {"ok": False, "reason": "layer is required"}
        direction = direction.strip().lower()
        if direction not in ("up", "down"):
            return {"ok": False, "reason": "direction is up or down"}
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 64:
            return {"ok": False, "reason": "steps is a whole number from 1 to 64"}
        bridge = get_bridge()
        if not force:
            manager = await bridge.send_command_async("pcb.layer_stack_manager", {})
            physical = await bridge.send_command_async("pcb.physical_stack", {})
            diff = stack_manager_out_of_step(manager, physical)
            if diff:
                return {"ok": False,
                        "reason": ("the Layer Stack Manager disagrees with the board's "
                                   "stack; a move would write its values back over the "
                                   "board's. pcb_sync_stack_manager brings it in step "
                                   "(force=True moves anyway)"),
                        "out_of_step": diff}
        params: dict[str, Any] = {"layer": layer.strip(), "direction": direction,
                                  "steps": str(steps),
                                  "alone": "true" if alone else "false"}
        return await bridge.send_command_async(
            "pcb.move_layer", params, timeout=120.0)

    @mcp.tool()
    async def pcb_remove_layer(layer: str) -> dict[str, Any]:
        """Remove a copper layer from the PCB layer stack.

        Does nothing if the layer is not in the stack.

        Args:
            layer: Layer name, e.g. "MidLayer1", "InternalPlane2"

        Returns:
            Dictionary confirming the layer was removed.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.remove_layer", {"layer": layer}
        )
        return result

    @mcp.tool()
    async def pcb_modify_layer(
        layer: str,
        name: str = "",
        copper_thickness_mils: float = 0,
        dielectric_type: str = "",
        dielectric_height_mils: float = 0,
        dielectric_constant: float = 0.0,
        dielectric_material: str = "",
    ) -> dict[str, Any]:
        """Tune properties on an existing copper layer.

        Only the values given (non-empty, non-zero) are applied.

        Args:
            layer: Target layer name, e.g. "MidLayer1"
            name: New layer name (optional)
            copper_thickness_mils: New copper thickness in mils (optional);
                fractions are kept, 1 oz is 1.378
            dielectric_type: "none" | "core" | "prepreg" | "surface" (optional)
            dielectric_height_mils: New dielectric height in mils (optional);
                fractions are kept
            dielectric_constant: New Dk value (optional)
            dielectric_material: New dielectric material string (optional)

        Returns:
            Dictionary confirming the changes, and ``stack_manager``: the
            Layer Stack Manager's own copy of the stack brought in step, as
            pcb_sync_stack_manager reports it.
        """
        bridge = get_bridge()
        params: dict[str, str] = {"layer": layer}
        if name:
            params["name"] = name
        if copper_thickness_mils:
            params["copper_thickness_mils"] = f"{copper_thickness_mils:g}"
        if dielectric_type:
            params["dielectric_type"] = dielectric_type
        if dielectric_height_mils:
            params["dielectric_height_mils"] = f"{dielectric_height_mils:g}"
        if dielectric_constant:
            params["dielectric_constant"] = str(dielectric_constant)
        if dielectric_material:
            params["dielectric_material"] = dielectric_material
        result = await bridge.send_command_async("pcb.modify_layer", params)
        if isinstance(result, dict) and result.get("success") is not False:
            # The write does not reach the Layer Stack Manager's own copy.
            result["stack_manager"] = await sync_stack_manager(bridge)
        return result

    @mcp.tool()
    async def pcb_check_stackup(
        template: str,
        thickness_tol_pct: float = 5.0,
        er_tol: float = 0.05,
    ) -> dict[str, Any]:
        """Compare the active board's stack-up with a fab stack-up.

        Reads the board (``pcb_get_layer_stackup``) and compares copper
        thickness, the dielectric height under each copper layer and its
        Dk with the template (``design_list_stackups``). The board keeps
        one dielectric per copper gap; a template gap of several plies is
        summed (heights) and thickness-weighted (Dk) first, so a correct
        board is not reported wrong for having fewer entries. A different
        copper count is ONE finding. Read only.

        Args:
            template: stack-up name, e.g. "JLC04161H-7628"
            thickness_tol_pct: allowed difference in thickness, percent
            er_tol: allowed difference in Dk

        Returns:
            ``{"ok": True, "matches": bool, "findings": [...], "board":
            {...}}`` or the bridge's error.
        """
        from ..bridge.stackup import layer_stackup
        board = await layer_stackup(get_bridge())
        if not isinstance(board, dict) or "layers" not in board:
            return {"ok": False, "reason": "could not read the board stack-up",
                    "board": board}
        got = fab_library.compare_stackup(board, template,
                                          thickness_tol_pct=thickness_tol_pct,
                                          er_tol=er_tol)
        got["board"] = board.get("board_name")
        return got

    @mcp.tool()
    async def pcb_apply_stackup_template(
        template: str, dry_run: bool = True,
    ) -> dict[str, Any]:
        """Give the active board a fab stack-up's thicknesses and Dk.

        A dry run by default: it returns the ``pcb_modify_layer`` calls it
        would make. With ``dry_run=False`` it makes them, each read back.
        Existing layers only: a board with a different copper count is
        refused (add or remove layers first). If a call fails part way,
        the result says which layers changed and which did not.

        Args:
            template: stack-up name, e.g. "JLC04161H-7628"
            dry_run: True to only plan (default)

        Returns:
            ``{"ok", "template", "calls", "dry_run"}``, plus per-layer
            ``results`` and ``changed`` / ``not_changed`` when applied.
        """
        from ..bridge.stackup import layer_stackup
        bridge = get_bridge()
        board = await layer_stackup(bridge)
        if not isinstance(board, dict) or "layers" not in board:
            return {"ok": False, "reason": "could not read the board stack-up",
                    "board": board}
        plan = fab_library.plan_apply(board, template)
        if not plan["ok"] or dry_run:
            return {**plan, "dry_run": dry_run}
        results, changed, not_changed = [], [], []
        for call in plan["calls"]:
            params = {k: (f"{v:g}" if isinstance(v, float) else str(v))
                      for k, v in call.items()}
            try:
                res = await bridge.send_command_async("pcb.modify_layer", params)
            except Exception as exc:                        # noqa: BLE001
                res = {"success": False, "error": str(exc)}
            results.append({"layer": call["layer"], "result": res})
            ok = isinstance(res, dict) and res.get("success") is not False \
                and not res.get("rejected") and "error" not in res
            (changed if ok else not_changed).append(call["layer"])
        return {"ok": not not_changed, "template": plan["template"],
                "dry_run": False, "calls": plan["calls"], "results": results,
                "changed": changed, "not_changed": not_changed}

    @mcp.tool()
    async def pcb_set_plane_net(layer: str, net: str) -> dict[str, Any]:
        """Tie an internal plane layer to a net.

        A plane's net belongs to the layer; a polygon poured on a plane
        connects nothing.

        The net must exist on the board. A signal layer is refused
        (``NOT_A_PLANE``) and a layer the board lacks is ``UNKNOWN_LAYER``;
        "Internal Plane 1" and "InternalPlane1" both work. The net is
        read back, and if it did not take the reply is ``success: false``,
        ``applied: false``, with the board left unmarked.

        Args:
            layer: Internal plane layer, e.g. "InternalPlane1" or the name
                the stackup reports for it
            net: Existing net name to tie the plane to, e.g. "PGND"

        Returns:
            Dictionary with "success", "layer" (the RESOLVED layer),
            "layer_name", "net", "net_readback", "applied", "route" (which
            write took) and "note".
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.set_plane_net", {"layer": layer, "net": net}
        )
        return result

    @mcp.tool()
    async def pcb_get_board_outline() -> dict[str, Any]:
        """Get the board outline vertices and bounding rectangle.

        Returns outline geometry as a list of vertices (line segments and
        arcs) plus the bounding rectangle dimensions.

        Returns:
            Dictionary with "point_count", "vertices" array (each with
            index, kind, x, y, and optionally cx, cy, angle1, angle2 for arcs),
            "closing" (the vertex saved after the last, which must equal
            the first) with "closed", and "bounding_rect" (left, bottom,
            right, top in mils)
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_board_outline", {})
        return result

    @mcp.tool()
    async def pcb_get_selected_objects(
        properties: str = "ObjectId,X,Y,Layer,Net",
    ) -> dict[str, Any]:
        """Get properties of currently selected objects on the active PCB.

        Reads Altium's selection list, not the board: the quick way to
        read what is selected (``obj_query`` with ``Selected=true`` checks
        every object; ``pcb_get_copper(selected=True)`` gives geometry).

        Args:
            properties: Comma-separated property names to return; any
                name ``obj_query`` reads, e.g. ObjectId, X, Y, X1, Y1, X2,
                Y2, Layer, Net, Width, Name, Rotation, HoleSize, TopXSize,
                TopYSize, Size, Pattern, SourceDesignator, Text,
                Descriptor, Selected. A misspelt name reads blank.

        Returns:
            Dictionary with "objects" array and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_selected_objects",
            {"properties": properties},
        )
        return result

    @mcp.tool()
    async def pcb_set_layer_visibility(
        layer: str = "",
        visible: bool = True,
        layers: Optional[Any] = None,
    ) -> dict[str, Any]:
        """Show or hide a PCB layer, or several.

        Args:
            layers: Several layer names to set at once (a list, or a JSON
                list as text), instead of ``layer``.
            layer: Layer name string, e.g.:
                Copper: "TopLayer", "BottomLayer", "MidLayer1"-"MidLayer30"
                Overlay: "TopOverlay", "BottomOverlay"
                Mask: "TopPaste", "BottomPaste", "TopSolder", "BottomSolder"
                Plane: "InternalPlane1"-"InternalPlane16"
                Other: "DrillGuide", "DrillDrawing", "MultiLayer",
                       "KeepOutLayer", "Mechanical1" and up, or the
                       board's own name for a layer
            visible: True to show, False to hide

        Returns:
            Dictionary with layer name and visibility state
        """
        bridge = get_bridge()
        names = _layer_names(layer, layers)
        if not names:
            return {"success": False, "error": "give a layer, or layers"}
        if len(names) == 1:
            return await bridge.send_command_async(
                "pcb.set_layer_visibility",
                {"layer": names[0], "visible": "true" if visible else "false"})
        results = []
        for name in names:
            results.append(await bridge.send_command_async(
                "pcb.set_layer_visibility",
                {"layer": name, "visible": "true" if visible else "false"}))
        failed = [n for n, r in zip(names, results)
                  if isinstance(r, dict) and r.get("success") is False]
        return {"success": not failed, "visible": visible, "layers": names,
                "failed": failed, "results": results}

    @mcp.tool()
    async def pcb_repour_polygons(
        names: Optional[list[str]] = None,
        indices: Optional[list[int]] = None,
        exclude: Optional[list[str]] = None,
        board_path: str = "",
        timeout: float = 60.0,
        clean_first: bool = False,
        empty_only: bool = False,
        restore_shelved: bool = False,
    ) -> dict[str, Any]:
        """Repour poured polygons on the open PCB, in pour order.

        Each polygon is rebuilt through the API, so a changed clearance
        or board-edge rule takes effect. Shelved polygons stay shelved
        unless ``restore_shelved=True``.
        ``repoured`` is true only when at least one polygon was rebuilt
        and none failed; each item reports its copper pieces and poured
        area before and after, so a repour that changed nothing shows.

        With no filter every polygon is repoured. ``names`` and
        ``indices`` (places in the board's polygon order, as
        pcb_modify_polygon counts them) pick polygons and add up;
        ``exclude`` drops names and wins. Use them to redo many small
        pours quickly and a slow hatched one once, at the end.

        A large hatched pour can take minutes. The call waits up to 30
        times ``timeout`` while Altium reports it is still working, so
        the default of 60 s allows 30 minutes.

        Args:
            names: Polygon names to repour (any case).
            indices: Polygon indices to repour.
            exclude: Polygon names to leave alone.
            board_path: The .PcbDoc to act on. Empty uses the open board;
                a path is refused unless that file is the board opened.
            timeout: Seconds per wait window, see above.
            clean_first: Empty every selected poured polygon before any
                is rebuilt. Use it after polygons were moved: otherwise
                an early pour flows around later pours' stale copper and
                a later one can then fill the space it left.
            empty_only: Empty the selected poured polygons and rebuild
                none, leaving them with no copper until the next repour.
                For a command that avoids pour copper, such as
                Teardrops, so that the pours are poured around its result.
            restore_shelved: Restore shelved polygons on the board before
                repouring (Altium restores all shelved polygons at once).

        Returns:
            ``repoured``, counts of ``polygons`` (selected), ``skipped``,
            ``rebuilt``, ``shelved``, ``restored_shelved`` and ``failed``,
            ``clean``, ``empty`` and ``cleared_primitives``, per-polygon
            ``items``, and ``not_found``: requested names no polygon has.
        """
        for name in (names or []) + (exclude or []):
            if "|" in str(name):
                return {"repoured": False,
                        "error": f"polygon name {name!r} holds '|', which the "
                                 "request cannot carry"}
        params: dict[str, Any] = {}
        if names:
            params["names"] = "|".join(str(n) for n in names)
        if indices:
            params["indices"] = "|".join(str(int(i)) for i in indices)
        if exclude:
            params["exclude"] = "|".join(str(n) for n in exclude)
        if board_path:
            params["board_path"] = board_path
        if clean_first:
            params["clean"] = "true"
        if empty_only:
            params["empty"] = "true"
        if restore_shelved:
            params["restore_shelved"] = "true"
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.repour_polygons", params,
                                                 timeout=timeout)
        if isinstance(result, dict) and names:
            found = {str(it.get("name", "")).upper() for it in result.get("items") or []}
            dropped = {str(n).upper() for n in exclude or []}
            result["not_found"] = [n for n in names if str(n).upper() not in found
                                   and str(n).upper() not in dropped]
        return result

    @mcp.tool()
    async def pcb_polygon_repour_mode(mode: str = "") -> dict[str, Any]:
        """Read or set Altium's "Repour Polygons After Modification" preference.

        With ``always``, editing anything a pour touches rebuilds that pour
        after the edit, and a large hatched pour (tens of thousands of
        pieces) can then take minutes per edit. Set ``never`` before a run
        of geometry edits and repour once at the end with
        pcb_repour_polygons, which rebuilds whatever this is set to. Put
        the user's setting back afterwards: it is an application
        preference, not a board property, and it stays until changed.

        Args:
            mode: "" reads only; "never", "threshold" or "always" sets it.

        Returns:
            {"mode_before", "mode", "before", "after"}: names and Altium's
            raw values (0 never, 1 threshold, 2 always).
        """
        names = {0: "never", 1: "threshold", 2: "always"}
        mode = (mode or "").strip().lower()
        if mode and mode not in names.values():
            return {"success": False,
                    "error": f"mode must be never, threshold or always; got {mode!r}"}
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.polygon_repour_mode", {"mode": mode} if mode else {})
        if isinstance(result, dict) and "after" in result:
            result["mode_before"] = names.get(result.get("before"), "unknown")
            result["mode"] = names.get(result.get("after"), "unknown")
        return result

    @mcp.tool()
    async def pcb_set_board_shape(
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        shape: str = "rectangle",
        center_x: float = 0,
        center_y: float = 0,
        radius: float = 0,
        points: Optional[list[Any]] = None,
    ) -> dict[str, Any]:
        """Define the physical PCB board outline: a rectangle, a circle or
        a polygon.

        Overwrites the current board shape. Use this right after creating a
        new PCB document to establish the board size before placing parts.
        Coordinates are in mils.

        Args:
            x1: rectangle: first corner X.
            y1: rectangle: first corner Y.
            x2: rectangle: opposite corner X (corners in any order).
            y2: rectangle: opposite corner Y.
            shape: "rectangle" (default), "circle" or "polygon".
            center_x: circle: centre X.
            center_y: circle: centre Y.
            radius: circle: radius.
            points: polygon: the vertices in order, three or more, not
                repeating the first at the end. Each is ``[x, y]`` (a
                straight edge to the next vertex) or ``{"x", "y",
                "arc_center": [cx, cy], "clockwise": false}`` (an arc
                about that centre to the next vertex, counter-clockwise
                unless ``clockwise``). A round board with mounting tabs
                is arcs of the board circle between straight tab sides
                and an arc around each hole.

        Returns:
            ``success`` and the shape as written.
        """
        bridge = get_bridge()
        kind = str(shape or "rectangle").strip().lower()
        if kind == "circle":
            if radius <= 0:
                return {"success": False, "error": "a circle needs a positive radius"}
            return await bridge.send_command_async(
                "pcb.set_board_shape",
                {"shape": "circle", "cx": _mils(center_x),
                 "cy": _mils(center_y), "radius": _mils(radius)})
        if kind == "polygon":
            encoded, problem = _outline_vertices(points or [])
            if problem:
                return {"success": False, "error": problem}
            return await bridge.send_command_async(
                "pcb.set_board_shape",
                {"shape": "polygon", "points": encoded})
        if kind != "rectangle":
            return {"success": False,
                    "error": f"shape {shape!r} is not rectangle, circle or polygon"}
        result = await bridge.send_command_async(
            "pcb.set_board_shape",
            {"x1": _mils(x1), "y1": _mils(y1), "x2": _mils(x2), "y2": _mils(y2)},
        )
        return result

    @mcp.tool()
    async def pcb_place_polygon_rect(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        net: str = "",
        layer: str = "TopLayer",
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Drop a copper polygon pour on a rectangular area.

        Useful for placing a ground plane or power plane: pass the board's
        corners, the layer, and the net name (typically "GND"). Set
        pour_over=False to force the pour around same-net tracks/pads
        instead of covering them.

        On a board that is not a rectangle (round, flanged), draw the
        outline as a keep-out first (pcb_keepout_board_outline) and make
        the rectangle larger than the board: the pour stops at the
        keep-out, and copper left outside it, joined to nothing, is
        removed as dead copper.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            net: Net name to assign (empty = no-net fill, unusual)
            layer: Copper layer (default "TopLayer")
            pour_over: Pour over same-net objects (default True)
            remove_dead: Remove copper islands joined to nothing
                (default True).
            pour: Pour it now (default True). False skips the pour, so
                its hatch, grid or thresholds can be set first and it is
                poured once, with pcb_repour_polygons by the ``name`` in
                the reply. Altium may pour it anyway: ``poured`` reports
                the copper that is there.

        Returns:
            Dictionary confirming the polygon placement, with
            ``pour_skipped``, ``poured``, ``repour_mode`` and ``name``.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.place_polygon_rect",
            {
                "x1": _mils(x1),
                "y1": _mils(y1),
                "x2": _mils(x2),
                "y2": _mils(y2),
                "net": net,
                "layer": layer,
                "pour_over": "true" if pour_over else "false",
                "remove_dead": "true" if remove_dead else "false",
                "pour": "true" if pour else "false",
            },
        )
        return _pour_left(result)

    @mcp.tool()
    async def pcb_place_polygon(
        points: list[Any],
        net: str = "",
        layer: str = "TopLayer",
        name: str = "",
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Drop a copper polygon pour on an outline of straight edges.

        As pcb_place_polygon_rect, on any shape: a zone from another tool,
        an L-shaped plane. The pour keeps its clearance from other nets
        by the board's rules.

        Args:
            points: The outline, three or more ``[x, y]`` (or ``{x, y}``)
                in mils, in order; it closes by itself.
            net: Net of the pour; it must exist on the board.
            layer: Copper layer (default "TopLayer").
            name: The pour's name, to pour or find it again by.
            pour_over: Pour over same-net objects (default True).
            remove_dead: Remove islands joined to nothing (default True).
            pour: Pour it now (default True); False leaves it for one
                pcb_repour_polygons after the rest of the board is drawn
                (Altium may pour it anyway; see ``next_step``).

        Returns:
            ``placed``, ``vertices`` read back, ``name``, ``layer``,
            ``net``, ``poured`` and ``repour_mode``.
        """
        try:
            verts = [(float(p["x"]), float(p["y"])) if isinstance(p, dict)
                     else (float(p[0]), float(p[1])) for p in points or []]
        except (KeyError, IndexError, TypeError, ValueError):
            return {"ok": False, "reason": "each point is [x, y] or {x, y} in mils"}
        while len(verts) > 1 and verts[0] == verts[-1]:
            verts.pop()
        if len(verts) < 3:
            return {"ok": False, "reason": "an outline needs three or more points"}
        params = {"points": "/".join(f"{_mils(x)},{_mils(y)}" for x, y in verts),
                  "net": net, "layer": layer,
                  "pour_over": "true" if pour_over else "false",
                  "remove_dead": "true" if remove_dead else "false",
                  "pour": "true" if pour else "false"}
        if name:
            params["name"] = name
        return _pour_left(await get_bridge().send_command_async(
            "pcb.place_polygon_rect", params))

    @mcp.tool()
    async def pcb_keepout_board_outline(width_mils: float = 20) -> dict[str, Any]:
        """Draw the board outline on the Keep-Out layer.

        Every outline edge, arcs included, becomes a keep-out track or arc
        of ``width_mils`` centred on the edge. Copper on every layer (a
        pour, a route) then stays half that width plus the clearance rule
        from the board edge, and a pour larger than the board stops there.
        Edges already drawn on the Keep-Out layer are left alone, so a
        second call adds nothing.

        Args:
            width_mils: Keep-out width (default 20, so copper keeps 10 mil
                plus clearance from the edge).

        Returns:
            ``edges``, ``added``, ``already_there`` and ``width_mils``.
        """
        # Sent through _mils, so 12.5 mil stays 12.5 rather than 12.
        if type(width_mils) not in (int, float) or not 0 < width_mils < math.inf:
            return {"success": False, "error": "width_mils must be a number above 0"}
        return await get_bridge().send_command_async(
            "pcb.keepout_board_outline", {"width": _mils(width_mils)})

    @mcp.tool()
    async def pcb_place_polygon_board(
        net: str,
        layer: str = "TopLayer",
        edge_clearance_mils: float = 10,
        pour_over: bool = True,
        remove_dead: bool = True,
        pour: bool = True,
    ) -> dict[str, Any]:
        """Pour copper over the whole board shape, following its outline.

        The pour takes the board outline's own vertices, arcs included, so
        it fits a round or flanged board exactly. The outline is drawn on
        the Keep-Out layer first (pcb_keepout_board_outline, twice
        ``edge_clearance_mils`` wide), which keeps the copper that far
        plus the clearance rule from the edge. Pour every copper layer
        that wants it, then stitch them with pcb_place_stitching_vias.

        Args:
            net: Net of the pour, typically "GND". Must exist on the board.
            layer: Copper layer (default "TopLayer").
            edge_clearance_mils: Copper-free band inside the board edge
                (default 10; 0 draws no keep-out).
            pour_over: Pour over same-net objects (default True).
            remove_dead: Remove copper islands joined to nothing
                (default True).
            pour: Pour it now (default True); False skips the pour, to
                pour once with pcb_repour_polygons (by the ``name`` in the
                reply) after its settings are made. Altium may pour it
                anyway: ``poured`` reports the copper that is there.

        Returns:
            The pour (``vertices``, ``name``, ``layer``, ``net``,
            ``remove_dead``, ``pour_skipped``, ``poured``,
            ``repour_mode``) and ``keepout`` (what the keep-out outline
            added).
        """
        if type(edge_clearance_mils) not in (int, float) \
                or not 0 <= edge_clearance_mils < math.inf:
            return {"success": False,
                    "error": "edge_clearance_mils must be a number, 0 or more"}
        bridge = get_bridge()
        keepout: Any = None
        if edge_clearance_mils > 0:
            # The keep-out track is centred on the edge, so twice as wide.
            keepout = await bridge.send_command_async(
                "pcb.keepout_board_outline", {"width": _mils(edge_clearance_mils * 2)})
            if isinstance(keepout, dict) and keepout.get("success") is False:
                return {"success": False, "error": "the keep-out outline failed",
                        "keepout": keepout}
        result = await bridge.send_command_async(
            "pcb.place_polygon_board",
            {"net": net, "layer": layer,
             "pour_over": "true" if pour_over else "false",
             "remove_dead": "true" if remove_dead else "false",
             "pour": "true" if pour else "false"})
        if isinstance(result, dict):
            result["keepout"] = keepout
        return _pour_left(result)

    @mcp.tool()
    async def pcb_place_via_array(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        pitch: float = 50,
        net: str = "",
        size: float = 30,
        hole_size: float = 12,
        low_layer: str = "TopLayer",
        high_layer: str = "BottomLayer",
    ) -> dict[str, Any]:
        """Stitch vias in a regular grid across a rectangle.

        Typical use: GND stitching between top and bottom layer copper
        pours. Places vias at every (pitch × pitch) grid intersection
        inside the rectangle.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Opposite corner X in mils
            y2: Opposite corner Y in mils
            pitch: Grid spacing in mils (default 50)
            net: Net to assign (typically "GND"; empty = no net)
            size: Via pad diameter in mils (default 30)
            hole_size: Drill hole diameter in mils (default 12)
            low_layer: Start layer (default "TopLayer")
            high_layer: End layer (default "BottomLayer")

        Returns:
            Dictionary with count of vias placed and rectangle/pitch echo
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.place_via_array",
            {
                "x1": _mils(x1),
                "y1": _mils(y1),
                "x2": _mils(x2),
                "y2": _mils(y2),
                "pitch": _mils(pitch),
                "net": net,
                "size": _mils(size),
                "hole_size": _mils(hole_size),
                "low_layer": low_layer,
                "high_layer": high_layer,
            },
        )
        return result

    @mcp.tool()
    async def pcb_place_via(
        x: float,
        y: float,
        net: str = "",
        size: float = 50,
        hole_size: float = 28,
        low_layer: str = "TopLayer",
        high_layer: str = "BottomLayer",
        size_mm: float | None = None,
        hole_size_mm: float | None = None,
    ) -> dict[str, Any]:
        """Place a via at specific coordinates on the active PCB.

        Sizes take fractions of a mil, or millimetres through ``size_mm``
        and ``hole_size_mm``. A hole as wide as the pad is refused.

        Args:
            x: Via X position in mils
            y: Via Y position in mils
            net: Net name to assign (optional, empty = no net)
            size: Via pad diameter in mils (default 50)
            hole_size: Drill hole diameter in mils (default 28)
            low_layer: Start layer (default "TopLayer")
            high_layer: End layer (default "BottomLayer")
            size_mm: pad diameter in mm, used instead of ``size``
            hole_size_mm: hole diameter in mm, used instead of
                ``hole_size``

        Returns:
            Dictionary with placed via position and size (mils)
        """
        if size_mm is not None:
            size = float(size_mm) * MILS_PER_MM
        if hole_size_mm is not None:
            hole_size = float(hole_size_mm) * MILS_PER_MM
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x": _mils(x),
            "y": _mils(y),
            "size": _mils(size),
            "hole_size": _mils(hole_size),
            "low_layer": low_layer,
            "high_layer": high_layer,
        }
        if net:
            params["net"] = net
        result = await bridge.send_command_async("pcb.place_via", params)
        return result

    @mcp.tool()
    async def pcb_place_tracks(
        tracks: Optional[list[dict[str, Any]]] = None,
        board_path: str = "",
        file: str = "",
    ) -> dict[str, Any]:
        """Place many track segments on the active PCB in ONE IPC round-trip.

        One Altium transaction for the whole list. Past a few hundred,
        pass ``file`` instead, or create them with pcb_apply_geometry_map.

        Args:
            tracks: List of track dicts; another key is refused. Each takes:
                x1, y1, x2, y2 (required, in the session's unit,
                length_units; decimals are kept)
                width (the session's unit, default 10 mil; decimals are
                kept, so a 0.1 mm rule stays 0.1 mm), layer (default "TopLayer"; "current" =
                the editor's current layer, see pcb_layer_view),
                net_name or net (optional, empty = no net; a net the board
                does not have skips the track), stub (true marks a track
                shorter than its width as a real stub into a pad or via)
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.
            file: A JSON file holding the same list, or an object with it
                under "tracks"; in place of tracks.

            Example:
                [
                  {"x1": 5010, "y1": 4785, "x2": 5070, "y2": 4785,
                   "width": 10, "net_name": "NetC8_2"},
                  {"x1": 5070, "y1": 4785, "x2": 5070, "y2": 4862,
                   "width": 10, "net_name": "NetC8_2"},
                ]

        Returns:
            Dictionary with "placed" and "failed" counts, "zero_length"
            (tracks not placed because both ends are the same point),
            "unknown_layers" and "unknown_nets" naming what did not
            resolve, and, when any track took "current", "current_layer"
            and "on_current_layer". Nothing is placed, with error
            STAIRCASE_TRACKS or SHORT_TRACKS, when the tracks on a net
            hold a run drawn as a chain of tiny steps, or a track shorter
            than its own width that is not marked a stub.
        """
        tracks, refusal = items_from_file(tracks, file, "tracks")
        if refusal:
            return refusal
        from ..layout import staircase
        bad = _track_problem(tracks)
        if bad:
            return {"ok": False, "error": "BAD_TRACK", "reason": bad, "placed": 0}
        tracks = [{**t, "net_name": t.get("net_name") or t.get("net") or ""}
                  for t in tracks]
        # Routing is judged by its shape; a drawing with no net (a curve
        # on the overlay, a dot) is not.
        routed = [t for t in tracks if str(t.get("net_name") or "").strip()]
        stairs = staircase.find(routed)
        if stairs["staircase_count"]:
            return staircase.refusal(stairs, "The list")
        shorts = staircase.short(routed)
        if shorts["short_track_count"]:
            return staircase.short_refusal(shorts, "The list")
        parts = []
        for t in tracks:
            x1 = _mils(t["x1"])
            y1 = _mils(t["y1"])
            x2 = _mils(t["x2"])
            y2 = _mils(t["y2"])
            width = _mils(t.get("width", 10))
            layer = str(t.get("layer", "TopLayer"))
            net = str(t["net_name"])
            parts.append(f"{x1},{y1},{x2},{y2},{width},{layer},{net}")
        bridge = get_bridge()
        params = {"tracks": "|".join(parts)}
        if board_path:
            params["board_path"] = board_path
        return await bridge.send_command_async("pcb.place_tracks", params)

    @mcp.tool()
    async def pcb_place_vias(
        vias: Optional[list[dict[str, Any]]] = None,
        board_path: str = "",
        file: str = "",
    ) -> dict[str, Any]:
        """Place many vias on the active PCB in ONE IPC round-trip.

        One Altium transaction for the whole list; a list of one places
        a single via. Coordinates and sizes keep their decimals. Past a
        few hundred, pass ``file`` instead, or use pcb_apply_geometry_map.

        Args:
            vias: List of via dicts. Each dict supports:
                x, y (required, mils), size (default 50), hole_size
                (default 28), low_layer (default "TopLayer"), high_layer
                (default "BottomLayer"), net (optional, empty = no net);
                size_mm and hole_size_mm in place of size and hole_size
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.
            file: A JSON file holding the same list, or an object with it
                under "vias"; in place of vias.

        Returns:
            Dictionary with "placed" and "failed" counts, "unknown_layers"
            naming any layer pair and "unknown_nets" any net that did not
            resolve; a via on an unknown net is not placed. Error BAD_VIA,
            with nothing placed, when an entry has a key that is not read
            or a hole that is not smaller than its pad.
        """
        vias, refusal = items_from_file(vias, file, "vias")
        if refusal:
            return refusal
        parts = []
        known = {"x", "y", "size", "hole_size", "size_mm", "hole_size_mm",
                 "low_layer", "high_layer", "net"}
        for n, v in enumerate(vias):
            strange = sorted(set(v) - known)
            if strange:
                return {"success": False, "error": "BAD_VIA",
                        "reason": f"via {n} has {', '.join(strange)}, which is not read; a "
                                  f"via takes {', '.join(sorted(known))}. Nothing was placed."}
            size = v.get("size", 50)
            hole = v.get("hole_size", 28)
            if v.get("size_mm") is not None:
                size = float(v["size_mm"]) * MILS_PER_MM
            if v.get("hole_size_mm") is not None:
                hole = float(v["hole_size_mm"]) * MILS_PER_MM
            try:
                sized = 0 < float(hole) < float(size)
            except (TypeError, ValueError):
                sized = False
            if not sized:
                return {"success": False, "error": "BAD_VIA",
                        "reason": f"via {n} has size {size} and hole {hole}: the hole must "
                                  "be above 0 and smaller than the pad. Nothing was placed."}
            parts.append(",".join([
                _mils(v["x"]), _mils(v["y"]),
                _mils(size), _mils(hole),
                str(v.get("low_layer", "TopLayer")),
                str(v.get("high_layer", "BottomLayer")),
                str(v.get("net", "")),
            ]))
        bridge = get_bridge()
        params = {"vias": "|".join(parts)}
        if board_path:
            params["board_path"] = board_path
        return await bridge.send_command_async("pcb.place_vias", params)

    @mcp.tool()
    async def pcb_place_arc(
        x_center: float,
        y_center: float,
        radius: float,
        start_angle: float = 0,
        end_angle: float = 360,
        width: float = 10,
        layer: str = "TopLayer",
        keepout: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Place an arc on the active PCB.

        Creates a circular arc segment defined by center, radius, and
        angular range. For many arcs ``pcb_place_arcs`` takes the list
        and resolves each layer and net once.

        Args:
            x_center: Arc center X position in mils
            y_center: Arc center Y position in mils
            radius: Arc radius in mils
            start_angle: Start angle in degrees (default 0)
            end_angle: End angle in degrees (default 360 = full circle)
            width: Arc line width in mils (default 10)
            layer: PCB layer name (default "TopLayer")
            keepout: Mark the arc a keep-out, which routing and pours
                keep clear of. Omitted: on for "KeepOutLayer", off
                elsewhere; True on a copper layer keeps that layer
                clear only.

        Returns:
            Dictionary with placed arc geometry, layer and ``keepout``
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x_center": str(x_center),
            "y_center": str(y_center),
            "radius": str(radius),
            "start_angle": str(start_angle),
            "end_angle": str(end_angle),
            "width": str(width),
            "layer": layer,
        }
        if keepout is not None:
            params["keepout"] = "1" if keepout else "0"
        result = await bridge.send_command_async("pcb.place_arc", params)
        return result

    @mcp.tool()
    async def pcb_place_arcs(
        arcs: list[dict[str, Any]],
        width: float = 10,
        layer: str = "",
        net: str = "",
        keepout: Optional[bool] = None,
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place many arcs on the active PCB in ONE call and one Altium edit.

        Each layer and net name is looked up once for the whole list. Mils,
        decimals kept.

        Args:
            arcs: List of arc dicts. Each dict supports:
                x_center, y_center, radius (required),
                start_angle (default 0), end_angle (default 360),
                and optionally its own width, layer, net, keepout
            width: Line width for every arc that gives none (default 10)
            layer: Layer for every arc that gives none (default
                "TopLayer"). "current" = the editor's CURRENT layer, set
                with pcb_layer_view current_layer; it is read once per call
                and named in the reply, since a click on another layer tab
                between calls moves it.
            net: Net for every arc that gives none (empty = no net); an
                arc on a net the board does not have is skipped
            keepout: Mark the arcs keep-outs. Omitted: on for
                "KeepOutLayer", off elsewhere.
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "placed" and "failed" counts, "bad_geometry" (radius not above
            0 or a negative width), "unknown_layers" and "unknown_nets";
            "current_layer" / "on_current_layer" when arcs went there.
        """
        parts = []
        for a in arcs:
            own_keep = a.get("keepout")
            parts.append(",".join([
                _mils(a["x_center"]), _mils(a["y_center"]), _mils(a["radius"]),
                _angle_text(a.get("start_angle", 0)),
                _angle_text(a.get("end_angle", 360)),
                _mils(a["width"]) if a.get("width") is not None else "",
                _list_field(a.get("layer", ""), "layer"),
                _list_field(a.get("net", ""), "net"),
                "" if own_keep is None else ("1" if own_keep else "0"),
            ]))
        params: dict[str, Any] = {"arcs": "|".join(parts),
                                  "width": _mils(width)}
        if layer:
            params["layer"] = _list_field(layer, "layer")
        if net:
            params["net"] = _list_field(net, "net")
        if keepout is not None:
            params["keepout"] = "1" if keepout else "0"
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_arcs", params)

    @mcp.tool()
    async def pcb_place_pads(
        pads: list[dict[str, Any]],
        shape: str = "round",
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        corner_radius: int = 25,
        hole_size: float = 0,
        hole_length: float = 0,
        hole_rotation: float = 0,
        plated: bool = True,
        mask_expansion: Optional[float] = None,
        paste_expansion: Optional[float] = None,
        layer: str = "",
        net: str = "",
        units: str = "mil",
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place many free pads that are all ONE pad, moved, turned and
        named, in ONE call and one Altium edit.

        The pad is described once by the arguments; each item of ``pads``
        only says where it goes. Use for pad arrays, test point rows,
        fiducials, mounting holes.

        Args:
            pads: List of dicts: x, y (required), rotation (degrees,
                default 0), name, and optionally its own layer and net
            shape: "round" (default) / "rect" / "oct" / "roundrect";
                "rectangular", "octagonal", "rounded_rectangular" taken too
            x_size, y_size: Pad size (default 60 mil)
            corner_radius: roundrect corner, percent of half the shorter
                side (default 25)
            hole_size: Drill (0 = SMD). A pad with a hole goes on
                MultiLayer.
            hole_length: Slot length; above hole_size the hole is a slot
                along the pad's X, turned by hole_rotation
            plated: False for a non-plated hole
            mask_expansion, paste_expansion: Manual solder / paste mask
                expansion (omitted = the board's rules)
            layer: Copper layer of an SMD pad (default "TopLayer").
                "current" = the editor's CURRENT layer, read once and named
                in the reply.
            net: Net for every pad that gives none; a pad on a net the
                board does not have is skipped
            units: "mil" (default) or "mm" for every length
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "placed", "failed", "total", "slots", "unplated",
            "expansions", "property_failures", "unknown_layers",
            "unknown_nets"; "current_layer" / "on_current_layer" when pads
            went there.
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        unread = unread_keys(pads, _PLACED_PAD_KEYS, "pads")
        if unread:
            return {"error": "UNREAD_KEYS", "reason": unread
                    + ": the size, shape and hole are the call's own arguments",
                    "placed": 0}
        rows = []
        for p in pads:
            rows.append(",".join([
                format_length(p["x"]), format_length(p["y"]),
                _angle_text(p.get("rotation", 0)),
                _list_field(p.get("name", ""), "name"),
                _list_field(p.get("layer", ""), "layer"),
                _list_field(p.get("net", ""), "net"),
            ]))
        params: dict[str, Any] = {
            "pads": "|".join(rows),
            "shape": shape,
            "x_size": format_length(
                length_in(units, 60) if x_size is None else x_size),
            "y_size": format_length(
                length_in(units, 60) if y_size is None else y_size),
            "corner_radius": str(int(corner_radius)),
            "hole_size": format_length(hole_size),
        }
        if hole_length:
            params["hole_length"] = format_length(hole_length)
            params["hole_rotation"] = _angle_text(hole_rotation)
        if not plated:
            params["plated"] = "false"
        if mask_expansion is not None:
            params["mask_expansion"] = format_length(mask_expansion)
        if paste_expansion is not None:
            params["paste_expansion"] = format_length(paste_expansion)
        if layer:
            params["layer"] = _list_field(layer, "layer")
        if net:
            params["net"] = _list_field(net, "net")
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        if board_path:
            params["board_path"] = board_path
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_pads", params)

    @mcp.tool()
    async def pcb_place_custom_pads(
        pads: list[dict[str, Any]],
        units: str = "mil",
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place free pads on a board whose copper is an outline (Altium's
        custom pad shape), in ONE call and one Altium edit. The same pads
        lib_add_footprint_pads makes with shape "custom", on a board.

        Args:
            pads: List of dicts, each with:
                - outline (required): board points as in
                  lib_add_footprint_regions, [x, y] or [x, y, sweep] for
                  an arc edge. An outline of plain corners is rounded
                  with corner_radius_length (every convex corner) and
                  inside_radius (every concave one), both lengths.
                - x, y: the pad's anchor, where a track is routed to; it
                  must lie inside the copper (default: a point well
                  inside it, also for a U or L whose box middle is not)
                - name (or designator), net (one the board does not have
                  skips the pad and is named in ``unknown_nets``)
                - layer: SMD side, "TopLayer" (default) or "BottomLayer"
                - hole_size: a thru-hole pad on the multi-layer, the hole
                  at the anchor and inside the copper
            units: "mil" (default) or "mm" for every length, kept exact.
            board_path: The board to place on, taken by its path and
                refused when it is not open; empty acts on the board in
                front, which another session can change between calls.

        Returns:
            "added", "failed", "custom" (pads read back holding the
            shape), "unknown_layers", "unknown_nets", and per pad in
            ``pads`` its designator, custom, layer, hole, net and
            ``arc_edges``, the arc edges its shape kept (-1 unread).
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        if not pads:
            return {"ok": False, "reason": "pads is empty", "added": 0}
        payload, problems = _custom_pads_payload(pads, board=True)
        if problems:
            return {"ok": False, "reason": "; ".join(problems), "added": 0,
                    "total": len(pads)}
        params: dict[str, Any] = {"pads": payload}
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        if board_path:
            params["board_path"] = board_path
        return await get_bridge().send_command_async("pcb.place_custom_pads", params)

    @mcp.tool()
    async def pcb_place_text(
        text: str,
        x: float,
        y: float,
        layer: str = "TopOverlay",
        height: float = 60,
        rotation: float = 0,
        stroke: float = 0,
        kind: str = "",
        stroke_font: str = "",
        font_name: str = "",
        bold: bool | None = None,
        italic: bool | None = None,
        justification: str = "",
        frame_width: float = 0,
        frame_height: float = 0,
        inverted: bool | None = None,
        margin: float | None = None,
        mirror: bool | None = None,
    ) -> dict[str, Any]:
        """Place a text string on the active PCB.

        Args:
            text: Text content to place
            x: Text X position in the session's unit (length_units),
                as every length here. With a justification, the point
                the justification names (the centre for "center").
            y: Text Y position, as x.
            layer: PCB layer name (default "TopOverlay"). Common choices:
                "TopOverlay", "BottomOverlay", "TopLayer", "BottomLayer",
                "Mechanical1" and up, or the board's own layer name
            height: Text height (default 60 mil), decimals allowed
            rotation: Rotation angle in degrees (default 0); a justified
                text turns about its justification point.
            stroke: Stroke width; 0 keeps Altium's default.
                To resize existing designators use ``pcb_set_text_style``.
            kind: "stroke" or "truetype"; empty keeps Altium's default.
                font_name, bold, italic or inverted alone ask for truetype.
            stroke_font: "default", "sans_serif" or "serif" (stroke only).
            font_name: TrueType font name, e.g. "Arial".
            bold: TrueType bold.
            italic: TrueType italic.
            justification: top_left, top_center, top_right, center_left,
                center, center_right, bottom_left, bottom_center or
                bottom_right. Makes the text multiline: Altium justifies a
                text only inside its frame, a single-line text ignores it.
            frame_width: Frame width; 0 = as wide as the text's
                longest line, measured on the placed text. A frame narrower
                than a line wraps it at its spaces: Altium grows a frame
                only to the longest word (plus margin).
            frame_height: Frame height; 0 = fitted to the text (all
                its lines).
            inverted: TrueType text cut out of a filled box (silkscreen
                labels). On a justified text the filled box is the frame,
                so frame_width / frame_height make the label larger.
            margin: Inverted margin, the minimum fill round the text.
            mirror: None mirrors a text on a bottom layer (BottomOverlay,
                BottomLayer, BottomSolder, BottomPaste), as Altium's Place
                String does, so it reads right from below. True / False
                force it (True for a bottom mechanical layer). The text
                keeps the box it has unmirrored, so x / y mean the same.

        Returns:
            Dictionary with placed text properties as read back from the
            placed text: height, stroke, kind, font_id, font_name, bold,
            italic, mirror, multiline, justification, frame, inverted,
            margin, location (the frame's corner) and bounds.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "text": text,
            "x": str(x),
            "y": str(y),
            "layer": layer,
            "height": str(height),
            "rotation": str(rotation),
        }
        if stroke:
            params["stroke"] = str(stroke)
        for name, value in (("kind", kind), ("stroke_font", stroke_font),
                            ("font_name", font_name),
                            ("justification", justification)):
            if value:
                params[name] = value
        for name, flag in (("bold", bold), ("italic", italic),
                           ("inverted", inverted), ("mirror", mirror)):
            if flag is not None:
                params[name] = "true" if flag else "false"
        for name, mils in (("frame_width", frame_width),
                           ("frame_height", frame_height)):
            if mils:
                params[name] = str(mils)
        if margin is not None:
            params["margin"] = str(margin)
        result = await bridge.send_command_async("pcb.place_text", params)
        return result

    @mcp.tool()
    async def pcb_place_fill(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        layer: str = "TopLayer",
        net_name: str = "",
    ) -> dict[str, Any]:
        """Place a rectangular copper fill on the active PCB.

        Creates a solid copper rectangle. Useful for thermal pads,
        ground planes, and copper pours in specific areas.

        Args:
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Second corner X in mils
            y2: Second corner Y in mils
            layer: PCB layer name (default "TopLayer")
            net_name: Net name to assign (optional, empty = no net)

        Returns:
            Dictionary with placed fill coordinates and layer
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
            "layer": layer,
        }
        if net_name:
            params["net_name"] = net_name
        result = await bridge.send_command_async("pcb.place_fill", params)
        return result

    @mcp.tool()
    async def pcb_start_polygon_placement(
        layer: str = "TopLayer",
        net_name: str = "",
    ) -> dict[str, Any]:
        """Start INTERACTIVE polygon pour placement on the active PCB.

        Starts Altium's polygon placement mode; a person then draws the
        outline in Altium. It does NOT make a polygon from coordinates
        (pcb_place_polygon_rect and pcb_place_polygon_board do).

        Args:
            layer: Target copper layer (default "TopLayer")
            net_name: Net to assign to the polygon pour (optional)

        Returns:
            Dictionary confirming polygon placement mode was initiated
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"layer": layer}
        if net_name:
            params["net_name"] = net_name
        result = await bridge.send_command_async("pcb.start_polygon_placement", params)
        return result

    @mcp.tool()
    async def pcb_create_design_rule(
        name: str,
        rule_type: str = "clearance",
        value: float = 10,
        max_value: Optional[float] = None,
        favored_value: Optional[float] = None,
        max_uncoupled_length: Optional[int] = None,
        scope: str = "",
        net_scope: str = "different_nets",
        allowed: Optional[bool] = None,
        connect_style: str = "direct",
        match_mode: Optional[str] = None,
    ) -> dict[str, Any]:
        """Create a new design rule on the active PCB.

        Args:
            name: Rule name (e.g., "Min Clearance 6mil"). A name already on
                the board is refused (RULE_EXISTS).
            rule_type: "polygon_connect" / "plane_connect" (no value:
                connect_style decides, e.g. scope "IsVia" with "direct"
                so vias never get thermal reliefs; set relief widths
                and gaps afterwards with pcb_set_rule_properties),
            rule_type: "clearance" (value = gap), "width" (value = min,
                max_value/favored_value optional), "via_size" (value = min
                hole), "differential_pairs" (value = min gap, max_value,
                favored_value, max_uncoupled_length),
                "solder_mask_expansion" / "paste_mask_expansion" (value =
                SIGNED radial expansion; negative with scope "IsVia" tents
                vias), "vias_under_smd" (set ``allowed``, not value),
                "length" (value = min length, max_value = max),
                "signal_impedance" (value = min ohms, max_value = max),
                "flight_time_rising" / "flight_time_falling" (value =
                max flight time in ns). These four read their limits back
                in ``limits``; change them later with
                pcb_set_rule_properties. "matched_lengths" (value =
                tolerance; scope a net / pair / xSignal class)
                reads its settings back in ``settings``; a delay
                tolerance or a target: pcb_set_rule_properties.
            value: Primary value, a length in the session's unit
                (length_units) for the length kinds (the MIN for ranged
                kinds).
            max_value: MAX for ranged kinds (default 5x value).
            favored_value: Preferred value (default value).
            max_uncoupled_length: differential_pairs only, the session's
                unit (default 1000 mil).
            scope: Query for Scope1, matching the kind: "InNet('GND')",
                "InNetClass('Power')" or "All" for net rules;
                "InDifferentialPair('USB')" or "IsDifferentialPair" for
                pairs (InNet on a pair rule never matches). Bracket
                comparisons: "IsPad And (HoleSize > 3)"; the unbracketed
                form is refused with ``suggested_scope``; a function
                Altium does not list is told in ``scope_warning``.
            net_scope: "different_nets" (default), "any_net" or
                "same_net"; ignored by pair, mask and via-in-pad rules.
            allowed: vias_under_smd only: False forbids via-in-pad.
                Omitted means True, Altium's default.
            match_mode: matched_lengths only: "group" (the pairs,
                xSignals and nets in scope against each other, Altium's
                default) or "within_pair" (the two nets of each pair).

        Returns:
            Dictionary with created rule details.

        Component, hole-to-hole and board-outline clearance rules cannot
        be created; existing ones can be changed with
        pcb_set_rule_properties.
        """
        params = create_rule_params(
            name, rule_type, value, max_value, favored_value, max_uncoupled_length,
            scope, net_scope, allowed, connect_style, match_mode)
        if "name" not in params:
            return params
        return await _rule_edit("pcb_create_design_rule", params,
                                "pcb.create_design_rule", params)

    @mcp.tool()
    async def pcb_delete_design_rule(
        name: str,
    ) -> dict[str, Any]:
        """Delete a design rule by name from the active PCB.

        Args:
            name: Exact name of the design rule to delete

        Returns:
            Dictionary confirming deletion
        """
        return await _rule_edit("pcb_delete_design_rule", {"name": name},
                                "pcb.delete_design_rule", {"name": name})

    @mcp.tool()
    async def pcb_get_component_pads(
        designator: str,
    ) -> dict[str, Any]:
        """Get all pads of a specific PCB component.

        Returns detailed pad information including pin name, position,
        net assignment, size, and hole information.

        DATASHEET DISCIPLINE: Pad name -> pin function mapping comes
        from the footprint, which can be wrong (especially the thermal
        pad on QFN/DFN, which is rarely numbered consistently across
        vendors). Before stating which pin a pad corresponds to,
        cross-check the manufacturer datasheet's mechanical /
        recommended-land-pattern section. The response carries
        `_datasheet_guidance` + `_datasheet_parts`.

        Args:
            designator: Component reference designator (e.g., "U1", "J3")

        Returns:
            Dictionary with "designator", "pads" array (each with name,
            x, y, net, layer, hole_size, top_x_size, top_y_size,
            rotation), "pad_count", plus `_datasheet_guidance` +
            `_datasheet_parts`.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_component_pads",
            {"designator": designator},
        )
        if isinstance(result, dict):
            explicit = [{
                "manufacturer": "",
                "part_number": "",
                "designators": designator,
            }]
            return tag_response(
                result,
                explicit_parts=explicit,
                context="pcb_get_component_pads",
            )
        return result

    @mcp.tool()
    async def pcb_flip_component(
        designator: str,
    ) -> dict[str, Any]:
        """Flip a component to the other side of the board (top to bottom
        or bottom to top).

        The part is mirrored left-right about its origin, as seen from the
        top, and Altium changes the rotation it reports. To end at an
        exact place and rotation, use pcb_import_placement with ``side``,
        which sets the rotation after the flip.

        Args:
            designator: Component reference designator (e.g., "U1", "R5")

        Returns:
            Dictionary with designator, old_layer, and new_layer
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.flip_component",
            {"designator": designator},
        )
        return result

    @mcp.tool()
    async def pcb_align_components(
        designators: str,
        alignment: str = "left",
    ) -> dict[str, Any]:
        """Align multiple PCB components along a common edge or center.

        Args:
            designators: Comma-separated component reference designators
                (e.g., "R1,R2,R3,R4")
            alignment: Alignment mode. Options:
                "left" - Align to leftmost X
                "right" - Align to rightmost X
                "top" - Align to topmost Y
                "bottom" - Align to bottommost Y
                "center_x" - Center horizontally
                "center_y" - Center vertically

        Returns:
            Dictionary with alignment result and component count
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.align_components",
            {"designators": designators, "alignment": alignment},
        )
        return result

    @mcp.tool()
    async def pcb_snap_to_grid(
        designator: str,
        grid_size: float = 50,
    ) -> dict[str, Any]:
        """Snap a component to the nearest grid point.

        Rounds the component's X and Y position to the nearest multiple
        of the specified grid size.

        Args:
            designator: Component reference designator (e.g., "U1", "R5")
            grid_size: Grid spacing in mils (default 50)

        Returns:
            Dictionary with designator, old and new positions, and grid_size
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.snap_to_grid",
            {"designator": designator, "grid_size": _mils(grid_size)},
        )
        return result

    @mcp.tool()
    async def pcb_get_diff_pair_rules() -> dict[str, Any]:
        """Get all differential pair routing rules from PCB design rules.

        The routing rules, not the pairs themselves
        (pcb_get_differential_pairs lists those).

        Returns:
            Dictionary with "diff_pair_rules" array (each with name, enabled,
            scope_1, scope_2, comment, descriptor) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_diff_pair_rules", {})
        return result

    @mcp.tool()
    async def pcb_get_vias(net: str = "", offset: int = 0, limit: int = 0) -> dict[str, Any]:
        """Get the vias on the active PCB board.

        Returns via position, pad size, hole size, net assignment, and
        start/end layer. Positions are absolute (not from the board origin).

        Args:
            net: Only this net's vias (exact name). Empty is every via.
                Every via is still looked at; ``obj_query("eViaObject",
                ..., filter="Net=GND")`` reads only the net's own.
            offset, limit: Page a large board; limit 0 returns every match.

        Returns:
            Dictionary with "vias" array (each with x, y, size, hole_size,
            net, low_layer, high_layer), "count" (every via that matches),
            "returned" (on this page), "offset" and "more".
        """
        if offset < 0 or limit < 0:
            return {"ok": False, "reason": "offset and limit are 0 or more"}
        ask: dict[str, Any] = {}
        if net:
            ask["net"] = net
        if offset:
            ask["offset"] = str(offset)
        if limit:
            ask["limit"] = str(limit)
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_vias", ask)
        return result

    @mcp.tool()
    async def pcb_calc_polygon_area(
        net: str = "",
        layer: str = "",
    ) -> dict[str, Any]:
        """Report the area of each copper polygon on the active board.

        Returns each polygon's overall boundary area in square mils and
        square millimetres, optionally filtered by net and/or layer.
        Useful for estimating copper coverage / plane area.

        Args:
            net: Only polygons on this net (optional).
            layer: Only polygons on this layer name (optional).

        Returns:
            Dict with ``polygons`` (each: name, net, layer, area_sq_mils,
            area_sq_mm) and ``count``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        if layer:
            params["layer"] = layer
        return await bridge.send_command_async("pcb.calc_polygon_area", params)

    @mcp.tool()
    async def pcb_set_via_soldermask_relief(
        expansion_mils: float = 4,
        net: str = "",
    ) -> dict[str, Any]:
        """Open the solder mask round each via's barrel, measured from the
        hole edge, on both sides.

        The opening is the hole plus ``expansion_mils``, written as a
        manual value on both sides (a linked via still stores the bottom
        one) and read back into ``vias_verified``. Vias inside footprints
        are written too (``pcb_set_via_tenting`` leaves them alone). A rule scoped
        ``IsVia`` also covers vias placed later:
        ``pcb_create_design_rule(rule_type="solder_mask_expansion",
        scope="IsVia", value=<mils>)``.

        Args:
            expansion_mils: Mask expansion from the hole edge, in mils.
                Default 4.
            net: Only vias on this net. Empty means every via.

        Returns:
            ``vias_matched``, ``vias_verified``, ``expansion_mils``,
            ``net``, ``from_hole_edge``.
        """
        params: dict[str, Any] = {"expansion_mils": format_length(expansion_mils)}
        if net.strip():
            params["net"] = net.strip()
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.set_via_soldermask_relief", params)

    @mcp.tool()
    async def pcb_set_via_tenting(
        points: Optional[list[dict[str, float]]] = None,
        net: str = "",
        top: Optional[bool] = None,
        bottom: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Set a board via's own Tenting Top / Bottom flags.

        Tenting holds only on a manual solder mask expansion, so a
        rule-driven via is switched to a manual mask at the values it
        already has (``mask_made_manual``). Every flag is read back. Vias inside
        footprints are skipped: use ``lib_set_via_properties`` in the
        PcbLib.

        Args:
            points: ``[{x, y}]`` in the session's unit (length_units);
                each picks the via whose pad
                covers that point (nearest centre wins).
            net: Without points, every free via on this net; with points,
                only vias on this net are considered.
            top, bottom: True tents that side, False opens it; leave one
                out to keep it as it is.

        Returns:
            ``matched``, ``changed``, ``failed``, ``points_without_a_via``,
            ``footprint_vias_skipped`` and ``vias`` [{x_mils, y_mils, net,
            tenting_top, tenting_bottom, mask_made_manual, ok}].
        """
        if top is None and bottom is None:
            return {"ok": False, "reason": "top and/or bottom say what to set"}
        if not points and not net.strip():
            return {"ok": False, "reason": "points or net say which vias"}
        params: dict[str, Any] = {}
        if points:
            try:
                params["points"] = ";".join(
                    f"{float(p['x'])},{float(p['y'])}" for p in points)
            except (KeyError, TypeError, ValueError):
                return {"ok": False, "reason": "each point is {x, y}"}
        if net.strip():
            params["net"] = net.strip()
        if top is not None:
            params["top"] = "true" if top else "false"
        if bottom is not None:
            params["bottom"] = "true" if bottom else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.set_via_tenting", params)

    @mcp.tool()
    async def pcb_get_mech_layer_names(
        count_primitives: bool = True,
    ) -> dict[str, Any]:
        """Every enabled mechanical layer on the board, and what is on it.

        ``primitive_count`` counts what sits on each layer: 0 is a spare
        layer, -1 not counted. Every enabled layer is listed, shown or
        not (``displayed``). ``kind`` is what the layer is FOR; a kind
        belongs to one layer (a paired kind to the pair), so assigning it
        moves it. ``kind_id`` -1 means this build has no layer kinds.

        Args:
            count_primitives: Count what sits on each layer. The board is
                walked once per enabled layer, so pass False when only
                the names are wanted.

        Returns:
            Dict with ``mechanical_layers`` (each: layer, number, name,
            enabled, displayed, kind, kind_id, partner_layer -- the
            enabled layer it is paired with, or None -- and
            primitive_count),
            ``count``, ``occupied_count``, ``counted_primitives`` and
            ``scanned_to``, the layer number the scan stopped at.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.get_mech_layer_names",
            {"count_primitives": "true" if count_primitives else "false"})

    @mcp.tool()
    async def pcb_set_mech_layers(
        layers: list[dict[str, Any]],
        tidy_pairs: bool = False,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Name, enable and kind the mechanical layers of the open BOARD.

        The board counterpart of ``lib_set_mech_layers`` (which refuses
        a PcbDoc). Every change is read back, and one that did not take
        is reported against its layer.

        A kind ending in Top or Bottom belongs to the layer PAIR, stored
        without the side ("Courtyard Top" is pair kind "Courtyard"):
        give both sides in one call and they are paired and given the
        kind. Single kinds such as "Fab Notes" need no partner.

        Read ``pcb_get_mech_layer_names`` first: moving a kind off a
        layer whose ``primitive_count`` is not 0 orphans that geometry
        from anything that finds the layer by purpose.

        Args:
            layers: One dict per layer. Keys: ``layer`` (required, e.g.
                "Mechanical13"), and any of ``name``, ``enabled``
                (bool), ``kind`` (e.g. "Courtyard Top"). A layer with
                none of the three is reported as nothing asked for.
            tidy_pairs: Remove layer pairs no kind justifies. Off by
                default, because it REMOVES pairs.
            timeout: Seconds.

        Returns:
            Dict with ``document``, ``layers`` (each: layer, changed,
            problem), ``changed``, ``failed``, ``kinds_displaced``,
            ``pairs_removed``, ``pairs_tidied`` and ``pairs_scanned_to``.
        """
        from .library import _encode_layer_ops

        encoded = _encode_layer_ops(layers)
        if isinstance(encoded, dict):
            return encoded

        params: dict[str, Any] = {"layers": encoded}
        if tidy_pairs:
            params["tidy_pairs"] = "true"

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.set_mech_layers", params, timeout=timeout,
        )
        return result or {}

    @mcp.tool()
    async def pcb_get_layer_display() -> dict[str, Any]:
        """Visibility and colour for every layer on the active board.

        Covers signal, plane, mechanical, mask, paste, silk, keepout and
        multilayer. Each entry gives the internal ``layer`` id, the user's
        ``name`` for it, whether it is ``visible``, ``in_stack``
        (a mid layer the stack does not use still reads as displayed), and
        its colour both as Altium's raw integer and as ``color_hex``.

        ``color_hex`` is #RRGGBB; the raw integer is byte-reversed.

        Returns:
            Dict with ``layers``, ``count`` and ``visible_count``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.get_layer_display", {})

    @mcp.tool()
    async def pcb_layer_view(
        show: Optional[Any] = None,
        hide: Optional[Any] = None,
        lock: Optional[Any] = None,
        unlock: Optional[Any] = None,
        current_layer: str = "",
        single_layer_mode: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Read the board view, and change it in one call.

        With no arguments it only reads. The reply lists every layer with
        ``visible``, Mechanical17 and up included (enabled ones only), and
        for a mechanical layer ``single_layer_lock``: whether it stays drawn
        in single layer mode (the Ctrl+click lock in View Configuration).
        It also gives ``current_layer`` and ``single_layer_mode``, which is
        enough to put a view back the way it was.

        With a PcbLib in front it reads and changes the library's own
        view, the footprint being edited, never another open board.

        Args:
            show: Layers to display (a list, or text with commas).
            hide: Layers to hide.
            lock: Mechanical layers to keep drawn in single layer mode.
            unlock: Mechanical layers to release from that.
            current_layer: The layer to make current.
            single_layer_mode: True or False to switch single layer mode.

        A layer is a stack name, an id such as "Mechanical21", or the
        user's name of any mechanical layer. Every write is read back:
        ``not_applied`` lists what did not take, ``unknown_layers`` the
        names that matched no layer. View state only; the board is not
        marked modified.
        """
        params: dict[str, str] = {}
        for key, value in (("show", show), ("hide", hide), ("lock", lock),
                           ("unlock", unlock)):
            names = _layer_names("", value)
            if names:
                params[key] = ",".join(names)
        if current_layer:
            params["current_layer"] = current_layer
        if single_layer_mode is not None:
            params["single_layer_mode"] = "true" if single_layer_mode else "false"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.layer_view", params)

    @mcp.tool()
    async def pcb_layer_info(
        names: Optional[Any] = None,
        used_layers: bool = False,
    ) -> dict[str, Any]:
        """Plain facts about the board's layers. Reads only.

        Always gives ``signal_layer_count`` (the layer stack's own count)
        and ``electrical_layers``, the copper and plane layers in stack
        order. Each layer has ``id`` (Altium's layer number), ``token``
        (Altium's name for it, as "Top Layer"), ``layer`` (the name the
        other pcb_ tools take, as "TopLayer"), ``name`` (the user's name),
        ``plane``, and ``used``: whether any primitive sits on it.

        With a PcbLib in front it reads the library's own board, the
        footprint being edited, never another open board.

        Args:
            names: Layer names to look up (a list, or text with commas),
                converted the way Altium's scripts convert one. Each comes
                back under ``names`` with ``asked`` and the fields above,
                or ``unknown`` true when Altium knows no layer by it.
                ``matches`` is false when Altium took the name for a layer
                whose token, name and user name all differ from it.
            used_layers: True to add ``used_layers``: every layer anything
                sits on, Mechanical17 and up included, enabled or not.
        """
        params: dict[str, str] = {}
        asked = _layer_names("", names)
        if asked:
            params["names"] = ",".join(asked)
        if used_layers:
            params["used_layers"] = "true"
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.layer_info", params)

    @mcp.tool()
    async def pcb_view(
        action: str = "get",
        left: Optional[float] = None,
        bottom: Optional[float] = None,
        right: Optional[float] = None,
        top: Optional[float] = None,
    ) -> dict[str, Any]:
        """Read or set the area of the board the PCB editor shows.

        Save the user's view with ``action="get"``, zoom wherever the work
        needs, then put the view back with ``action="set"`` and the saved
        ``left``, ``bottom``, ``right``, ``top``.

        Args:
            action: "get" (the default) reads the view; "set" zooms the
                editor on the rectangle given.
            left, bottom, right, top: the rectangle for "set", in mils
                (board coordinates, kept to 0.0001 mil).

        Returns:
            ``left``, ``bottom``, ``right``, ``top``, ``width`` and
            ``height`` of the view in mils. After "set" these are read back
            from the editor: Altium fits the rectangle to the window's
            shape, so the view shown is larger than the one asked for on
            one axis. The view moves in fixed steps; "set" also returns
            ``centre_error_mils``, at most half a step. A rectangle
            read by "get" after any zoom puts that view back exactly. On a
            board just opened, "get" reads the view saved in the file, which
            Altium refits to the window on the first zoom. A missing side,
            right <= left or top <= bottom is refused (BAD_RECT). View state
            only; the board is not marked modified.
        """
        act = (action or "get").strip().lower()
        if act == "get":
            return await get_bridge().send_command_async(
                "pcb.view", {"action": "get"})
        if act != "set":
            return {"success": False, "error": "BAD_ACTION",
                    "reason": 'action is "get" or "set"'}
        sides = {"left": left, "bottom": bottom, "right": right, "top": top}
        missing = [k for k, v in sides.items() if v is None]
        if missing:
            return {"success": False, "error": "BAD_RECT",
                    "reason": "set needs " + ", ".join(missing)}
        if right <= left or top <= bottom:
            return {"success": False, "error": "BAD_RECT",
                    "reason": "right must be above left and top above bottom"}
        params = {"action": "set"}
        params.update({k: f"{float(v):.4f}" for k, v in sides.items()})
        return await get_bridge().send_command_async("pcb.view", params)

    @mcp.tool()
    async def pcb_pick(
        action: str = "object",
        prompt: str = "",
        x: Optional[float] = None,
        y: Optional[float] = None,
        kinds: Optional[Any] = None,
        timeout_s: float = 120.0,
    ) -> dict[str, Any]:
        """Let the user pick a point or an object in Altium, and read what it is.

        "location" and "object" wait for the user to click in Altium: tell
        them what to click before the call. The board or PCB library must
        be the document in front (a PcbLib: the footprint being edited).
        The bridge answers nothing else until the click; Esc in Altium
        cancels. Nothing is changed.

        Args:
            action: "location" waits for a click on a point; "object" (the
                default) for a click on an object; "object_at" gives the
                object at x, y at once, asking the user only when several
                objects are there.
            prompt: the status bar text Altium shows while it waits.
            x, y: the point for "object_at", in absolute board coordinates
                (the frame of obj_query's X and Y, not from the origin).
            kinds: the kinds a pick may return, a list or text with commas:
                track, arc, via, pad, fill, region, text, polygon,
                component, body, dimension, connection, split_plane.
                Default: all but the last two; then a click inside a
                placed part can answer the part: ask for pad for pads.
            timeout_s: how long each wait for the reply lasts, in seconds.

        Returns:
            For "location": ``cancelled`` (Esc), ``x``, ``y``,
            ``from_origin`` (from the board origin, the editor origin in a
            library) and ``origin``. For an object: ``found`` (false when
            the click hit no object of those kinds, or on Esc), ``kind``,
            ``object_type``, ``layer``, ``net`` (copper kinds), ``name``
            or ``text``, ``x`` / ``y`` where the kind has a position (a
            track gives ``x1``..``y2``), ``bounds``, ``component`` (its
            owner), ``in_component``, ``in_polygon``,
            ``is_free_primitive``, and ``filter``:
            ``BoundsLeft=..|BoundsBottom=..`` in mils, which obj_query and
            obj_modify take with ``object_type`` to reach that object.
            Lengths are in the session unit. Layers past Mechanical16 may
            not be pickable.
        """
        act = (action or "object").strip().lower()
        if act not in ("location", "object", "object_at"):
            return {"success": False, "error": "BAD_ACTION",
                    "reason": 'action is "location", "object" or "object_at"'}
        params: dict[str, str] = {"action": act}
        if prompt:
            params["prompt"] = prompt
        if act == "object_at":
            if x is None or y is None:
                return {"success": False, "error": "MISSING_PARAM",
                        "reason": "object_at needs x and y"}
            params["x"] = f"{float(x):.4f}"
            params["y"] = f"{float(y):.4f}"
        if isinstance(kinds, str):
            names = kinds.strip().strip("[]").replace('"', "").split(",")
        else:
            names = [str(k) for k in (kinds or [])]
        names = [k.strip() for k in names if k.strip()]
        if names:
            params["kinds"] = ",".join(names)
        # A person has to click: each wait is far longer than a read's.
        wait = max(1.0, float(timeout_s or 120.0))
        return await get_bridge().send_command_async("pcb.pick", params,
                                                     timeout=wait)

    @mcp.tool()
    async def pcb_set_layer_color(layer: str, color: str) -> dict[str, Any]:
        """Recolour one layer.

        Read back before success is reported. Colour is a display setting
        of the installation, not saved in the board.

        Args:
            layer: Layer name, e.g. "TopOverlay" or "Mechanical13".
            color: Colour as "#RRGGBB".

        Returns:
            Dict with ``layer``, ``color`` and ``color_hex``.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.set_layer_color", {"layer": layer, "color": color}
        )

    @mcp.tool()
    async def pcb_set_mech_layer_kind(
        layer: str, kind: str, partner_layer: str = ""
    ) -> dict[str, Any]:
        """Set what a mechanical layer is FOR, not what it is called.

        Naming a layer "Courtyard Top" does not make it one: courtyard
        checks, assembly drawings, 3D bodies and via treatments read the
        KIND. A single kind ("Fab Notes") moves off any layer holding it
        (``cleared_from``). A kind ending in Top or Bottom belongs to a
        layer PAIR and needs ``partner_layer``; it moves off any other
        pair holding it (``pairs_released``). The write is read back.

        Args:
            layer: Mechanical layer, e.g. "Mechanical13".
            kind: e.g. "Courtyard Top", "Assembly Top", "3D Body Top",
                "Fab Notes", "Not Set", or a bare number. Read the
                current kinds with ``pcb_get_mech_layer_names``.
            partner_layer: The layer for the other side; required for a
                Top or Bottom kind.

        Returns:
            Dict with ``layer``, ``kind``, ``kind_id``, ``paired``,
            ``pair_kind``, ``partner_layer``, ``pairs_released`` and
            ``cleared_from``.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {"layer": layer, "kind": kind}
        if partner_layer:
            params["partner_layer"] = partner_layer
        return await bridge.send_command_async(
            "pcb.set_mech_layer_kind", params
        )

    @mcp.tool()
    async def pcb_delete_object(
        x: float,
        y: float,
        layer: str = "",
        object_type: str = "track",
    ) -> dict[str, Any]:
        """Delete a PCB object closest to specific coordinates on a layer.

        Finds the nearest matching object within 100 mils of the given
        coordinates and removes it from the board. Distance is to the
        object itself: a track by its segment less half its width, an arc
        by its curve, a via by its centre less its radius, anything else
        by its bounding rectangle (0 inside it). A point anywhere on a
        track finds that track.

        Args:
            x: Target X position in mils
            y: Target Y position in mils
            layer: PCB layer name to search; empty searches every layer,
                which is where a through via, a through-hole pad or a part
                is found (they sit on the multi-layer).
            object_type: Type of object to delete. Options:
                "track" - Track segment
                "via" - Via
                "fill" - Copper fill
                "text" - Text string
                "pad" - Free pad
                "arc" - Arc
                "polygon" - Copper polygon pour
                "region" - Region / split-plane
                "component" - Placed component
                (for bulk/filter-based deletes use ``obj_delete``)

        Returns:
            Dictionary with deleted status, object_type, distance_mils,
            the deleted object's net, layer and bbox_mils, and others_as_close:
            how many other objects were exactly as near, so a pick among
            equals is visible.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.delete_object",
            {"x": _mils(x), "y": _mils(y), "layer": layer, "object_type": object_type},
        )
        return result

    @mcp.tool()
    async def pcb_get_pad_properties(
        net: str = "",
        designator: str = "",
        limit: int = 500,
    ) -> dict[str, Any]:
        """Get detailed pad information filtered by net or component.

        Returns pad shape, size, hole, thermal relief, and solder/paste
        mask expansion details. Provide at least one filter (net or
        designator) to avoid returning all pads on the board. At most
        ``limit`` pads come back (``truncated`` says more were left), and
        every pad is looked at: for one part ``pcb_get_component_pads``;
        for one net ``obj_query("ePadObject", ..., filter="Net=GND")``.

        Args:
            net: Filter by net name (e.g., "GND", "VCC"). Optional.
            designator: Filter by component designator (e.g., "U1"). Optional.
            limit: The most pads to return (default 500).

        Returns:
            Dictionary with "pads" array (each with name, component, x, y,
            net, layer, shape, top_x_size, top_y_size, hole_size, rotation,
            is_smd, solder_mask_expansion, solder_mask_bottom_expansion,
            solder_mask_separate, paste_mask_expansion), "count" and
            "truncated".
            solder_mask_expansion is the TOP side when
            solder_mask_separate is true and both sides when it is false;
            the bottom value is stored either way and takes effect once
            the sides are unlinked. Expansions read 0 when the pad follows
            the board's rule.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {}
        if net:
            params["net"] = net
        if designator:
            params["designator"] = designator
        if type(limit) is not int or limit < 1:
            return {"ok": False, "reason": "limit is a whole number of 1 or more"}
        if limit != 500:
            params["limit"] = str(limit)
        result = await bridge.send_command_async("pcb.get_pad_properties", params)
        return result

    @mcp.tool()
    async def pcb_set_track_width(
        net_name: str,
        width_mils: float,
    ) -> dict[str, Any]:
        """Modify track width for all tracks on a specific net.

        Changes the width of every routed track segment assigned to
        the given net. Useful for adjusting power or signal trace widths.
        Tracks only: arcs keep their width (``obj_modify`` on eArcObject
        with ``Net=``). Footprint, pour and dimension tracks are left.

        Args:
            net_name: Name of the net whose tracks to modify (e.g., "VCC")
            width_mils: New track width in mils (e.g., 10, 20, 50)

        Returns:
            Dictionary with net_name, width_mils, and tracks_modified count
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.set_track_width",
            {"net_name": net_name, "width_mils": str(width_mils)},
        )
        return result

    @mcp.tool()
    async def pcb_get_unrouted_nets(reanalyze: bool = True) -> dict[str, Any]:
        """Get list of nets with unrouted connections (ratsnest lines).

        Identifies nets that still have ratsnest lines, meaning they are
        not fully routed. Useful for checking routing completion status.

        Stored connection lines go out of date, so by default Altium
        re-derives them first, those of nets with hidden connections
        too (the nets stay hidden). ``obj_query`` on ``eConnectionObject``
        lists each line with its ends.

        Args:
            reanalyze: re-derive the ratsnest before counting (default
                True). False reads the stored lines as they are, faster
                on a large board.

        Returns:
            Dictionary with "unrouted_nets" array (each with net name and
            unrouted_connections count), "net_count", "total_unrouted" and
            "reanalyzed" (False: some lines were read as stored)
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.get_unrouted_nets", {"reanalyze": "true" if reanalyze else "false"})
        return result

    @mcp.tool()
    async def pcb_get_polygons() -> dict[str, Any]:
        """Get all polygon pours on the active PCB with copper area.

        Outlines with true arcs: ``pcb_get_copper(kinds="polygon")``; one
        pour's poured copper: ``pcb_get_pour_copper``.

        Each row: ``index``, ``name``, ``net``, ``layer``,
        ``hatch_style``, ``pour_over``, ``poured`` (false when shelved),
        ``vertex_count``, ``bbox_mm2``, and:
          - ``area_sqmils`` / ``area_mm2``: the OUTLINE's area, arc
            edges included, unchanged by the pour and including copper
            cut away by clearances.
          - ``copper_area_mm2``: copper actually poured (regions minus
            their holes). A hatched pour is tracks, so its region area
            is 0.
          - ``copper_area_exact``: false when holes could not be read;
            the area then overstates the copper.
          - ``copper_pieces``: 0 on a poured polygon means nothing
            poured.

        Returns:
            Dict with ``{polygons: [...], count: N}``, and ``warning``
            naming the poured polygons that hold no copper.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_polygons", {})
        return _pours_without_copper(result)

    @mcp.tool()
    async def pcb_get_pour_outline(index: int, name: str = "") -> dict[str, Any]:
        """The outline one pour fills (not the copper it poured), arcs included,
        as Altium holds it.

        Args:
            index: The pour's ``index`` from pcb_get_polygons.
            name: Its ``name`` there. Positions shift as pours are added or
                removed, so a pour at ``index`` with another name is refused
                (POUR_CHANGED).

        Returns:
            ``index``, ``name``, ``net``, ``layer``, ``corners``, ``outline``
            (each ``at`` [x, y], and ``arc`` with ``centre``, ``radius``,
            ``from_deg``, ``to_deg`` where the edge is an arc), the
            ``closing_vertex`` and ``closes_on_first`` (a closing vertex off
            the first spikes the poured shape).
        """
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return {"ok": False, "reason": "index counts from 0"}
        ask = {"index": str(index)}
        if name.strip():
            ask["name"] = name.strip()
        return await get_bridge().send_command_async("pcb.pour_outline", ask)

    @mcp.tool()
    async def pcb_get_pour_copper(index: int, name: str = "") -> dict[str, Any]:
        """The copper one pour poured: every piece with its outline and holes.

        Args:
            index: The pour's ``index`` from pcb_get_polygons.
            name: Its ``name`` there. Positions shift as pours are added or
                removed, so a pour at ``index`` with another name is refused
                (POUR_CHANGED). Names repeat on many boards, so the index
                is what picks the pour.

        Returns:
            ``index``, ``name``, ``net``, ``layer``, ``pieces``, ``holes``,
            ``vertices``, ``area_sqmils`` (copper less its holes) and
            ``copper``: one entry per poured region with ``outlines`` and
            ``holes`` (each a list of [x, y] in mils, arcs as Altium
            flattened them) and its ``area_sqmils``. ``strokes`` counts the
            tracks and arcs of a hatched pour, which pcb_get_copper reads.
        """
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return {"ok": False, "reason": "index counts from 0"}
        ask = {"index": str(index)}
        if name.strip():
            ask["name"] = name.strip()
        return await get_bridge().send_command_async("pcb.pour_copper", ask)

    @mcp.tool()
    async def pcb_embedded_data(
        # str, not Optional[str]: offered "string or null", Claude Code
        # parsed JSON-looking text into an object and the call was refused.
        # The None default still tells a missing text from an empty one.
        action: str, name: str = "", text: str = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        """Keep named text records inside the board file, out of sight.

        Each record is an Altium embedded object on Mechanical1: it is saved
        with the PcbDoc, survives close and reopen, and is neither drawn nor
        selectable on the canvas, so a designer cannot move or delete it by
        accident. The data is plain text: encode JSON or anything else
        yourself; it comes back exactly as written. Not for secrets: anyone
        who opens the file can read it. Several records can share a name
        (another writer may have made one), so read, write and delete act
        on every record with that name, in board order.

        Args:
            action: ``list`` (every record: ``name``, ``length``, ``head`` =
                the first 200 characters, ``layer``), ``read`` (the full
                ``text`` of each record named ``name``), ``write`` (replace
                the text of every record named ``name``, or make one when
                there is none) or ``delete`` (remove every record named
                ``name``).
            name: The record's name, matched exactly (case and spaces
                count). Required for read, write and delete.
            text: The record's text, required for write. Sent unchanged.

        Returns:
            list: ``count`` and ``records``. read: ``found`` and ``records``
            with ``text``. write: ``created``, ``updated``, ``length`` and
            ``exact`` (the text read back equals the text sent). delete:
            ``deleted``. The board is marked modified after a write or a
            delete; save it to keep the change.

        Name and text are Latin-1 (U+0000 to U+00FF): an embedded record
        holds 8-bit text, so other characters are refused here rather than
        stored changed. Encode them first, for example as JSON with
        ``ensure_ascii=True``.
        """
        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "read", "write", "delete"):
            return {"ok": False, "reason": "action is list, read, write or delete"}
        if act != "list" and (not isinstance(name, str) or not name.strip()):
            return {"ok": False, "reason": f"name is required for {act}"}
        if act == "write" and not isinstance(text, str):
            return {"ok": False, "reason": "text is required for write"}
        for label, value in (("name", name if act != "list" else ""),
                             ("text", text if act == "write" else "")):
            wide = [c for c in value if ord(c) > 0xFF]
            if wide:
                return {"ok": False, "reason": (
                    f"{label} holds {len(wide)} character(s) beyond Latin-1 "
                    f"(first {wide[0]!r}, U+{ord(wide[0]):04X}); an embedded "
                    f"record holds 8-bit text and would store them changed. Encode them first, e.g. JSON "
                    f"with ensure_ascii=True")}
        ask: dict[str, str] = {"action": act}
        if act != "list":
            ask["name"] = name
        if act == "write":
            ask["text"] = text
        return await get_bridge().send_command_async("pcb.embedded_data", ask)

    @mcp.tool()
    async def pcb_special_strings(
        action: str = "list", names: str = "",
    ) -> dict[str, Any]:
        """List Altium's special strings on the active board, or resolve some.

        A special string is a text such as ``.Layer_Count`` that Altium
        draws as a value (``8``). Read only: nothing is left on the board.

        Args:
            action: ``list`` (default): every special string name Altium
                offers on a board, plus the names that belong to this board
                (for example ``.Total_Thickness(Board Layer Stack)``).
                ``resolve``: the value of each text in ``names``.
            names: For resolve, a ``|`` separated list of up to 200 texts,
                each a name (``.Layer_Count|.Total_Thickness|.Via_Count``)
                or mixed text (``Rev .Layer_Count/.Via_Count``).

        Each text is resolved the only way found to work from a script:
        placed as a temporary free text on the top overlay at the board
        origin, its converted string read, and removed again in the same
        call (one edit). Altium may still mark the board modified and keep
        an undo step that changes nothing.

        Only strings that a free text on a board can show resolve. Part
        strings (``.Designator``, ``.Comment``, a part parameter such as
        ``.Tolerance``) resolve only on a part's own text, and project
        parameters (``.Designer``) only on a board inside a project; on a
        free text they come back unresolved. Layer strings answer for the
        top overlay, where the text sits.

        Returns:
            list: ``count``, ``capped`` (the walk stopped at 2000),
            ``names`` and ``board_names``. resolve: ``count``, ``placed``,
            ``removed`` and ``strings``: per text ``name``, ``value`` (as
            Altium draws it), ``resolved`` (value present and different
            from the name) and ``underlying`` (the text as written, read
            back).
        """
        act = action.strip().lower() if isinstance(action, str) else ""
        if act not in ("list", "resolve"):
            return {"ok": False, "reason": "action is list or resolve"}
        if act == "list":
            return await get_bridge().send_command_async(
                "pcb.special_strings", {"action": "list"})
        items = [n for n in names.split("|") if n.strip()] if isinstance(names, str) else []
        if not items:
            return {"ok": False, "reason": (
                "names is required for resolve: a '|' list such as "
                ".Layer_Count|.Via_Count")}
        if len(items) > 200:
            return {"ok": False, "reason": f"at most 200 names in one call, got {len(items)}"}
        return await get_bridge().send_command_async(
            "pcb.special_strings", {"action": "resolve", "names": "|".join(items)})

    @mcp.tool()
    async def pcb_connected_copper(
        object_type: str = "",
        filter: str = "",
        pad: str = "",
        limit: int = 20000,
        include_objects: bool = False,
        select: bool = False,
        clear_selection: bool = False,
    ) -> dict[str, Any]:
        """The copper joined to one seed object, found by geometry, not net name.

        Altium's Tab-select grows from the editor's last clicked object and
        cannot be seeded from a script; this walk can. It finds copper of
        another net touching a net (a short), free copper with no net that
        touches it, and what a pour piece connects to. Each object found is
        searched round its bounding box; copper tracks, arcs, vias, pads,
        fills and copper regions join when they share a layer (or one spans
        every layer: a via, a through-hole pad) and Altium measures no gap.

        Args:
            object_type: The seed's object type (e.g. ``pad``, ``track``).
            filter: The generic filter for the seed (e.g.
                ``Component=U1|Name=3``); the first match is the seed.
            pad: Shorthand for a component pad, ``U1.3`` (designator, then
                the pad name after the first dot). Replaces object_type and
                filter.
            limit: The most objects the walk collects; ``capped`` says it
                stopped there. On a busy board a ground net of ~700 objects
                took about 30 s.
            include_objects: Add ``objects``: per object its ``kind``,
                ``layer``, ``net`` and bounding box in mils.
            select: Select every object found (the Selection Filter is
                bypassed for the run and put back afterwards). Otherwise the
                walk changes nothing.
            clear_selection: With select, deselect everything first.

        Returns:
            ``total``, counts per kind (``tracks``, ``arcs``, ``vias``,
            ``pads``, ``fills``, ``regions``), ``nets`` (sorted, unique;
            ``(no net)`` for copper with no net -- poured polygon pieces read
            no net, their net is on their polygon), ``ms``, ``capped``,
            ``selected`` with select, ``objects`` with include_objects.
            NOT_FOUND when the seed matches nothing, NOT_COPPER when it is not
            copper on a signal layer.
        """
        shorthand = pad.strip()
        if shorthand:
            designator, dot, name = shorthand.partition(".")
            designator, name = designator.strip(), name.strip()
            if not dot or not designator or not name or any(
                    c in shorthand for c in "|="):
                return {"ok": False, "reason": "pad is designator.pad, e.g. U1.3"}
            object_type = "pad"
            filter = f"Component={designator}|Name={name}"
        object_type = object_type.strip()
        if not object_type:
            return {"ok": False, "reason": "give object_type and filter, or pad"}
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            return {"ok": False, "reason": "limit must be a whole number of at least 1"}
        ask = {"object_type": object_type, "filter": filter.strip(), "max": str(limit)}
        if include_objects:
            ask["include_objects"] = "true"
        if select:
            ask["select"] = "true"
            if clear_selection:
                ask["clear_selection"] = "true"
        return await get_bridge().send_command_async("pcb.connected_copper", ask)

    @mcp.tool()
    async def pcb_update_free_primitive_nets() -> dict[str, Any]:
        """Design > Netlist > Update Free Primitives From Component Pads.

        Free tracks, arcs, vias, fills and regions with no net that touch a
        component pad take that pad's net, and copper touching them follows,
        as Altium decides. Altium asks "Update free-primitives nets from
        component-pad nets?" in a Confirm box; this tool presses Yes on that
        box, and on nothing else. Without UI Automation it refuses before
        sending anything: a direct bridge call (not through this tool)
        blocks the bridge until someone answers the Confirm box in Altium.

        Returns:
            What the bridge replied: ``no_net_before`` and ``no_net_after``
            (free copper with no net), ``changed_count`` and ``changed``
            (each object that gained a net, at most 200: ``kind``,
            ``layer``, ``net`` and its box ``x1``, ``y1``, ``x2``, ``y2``
            in mils), plus ``prompt_answered``.
        """
        import asyncio as _asyncio
        import threading as _threading

        from ..bridge.exceptions import AltiumTimeoutError
        from ..ui import uia, windows

        if not (windows.available() and uia.available()):
            return {"success": False, "prompt_answered": False, "reason": (
                "UI Automation is not available here, and Altium asks for "
                "confirmation in a modal box that would block the bridge "
                "until a person answers it, so nothing was sent")}
        if not windows.automation_enabled():
            return {"success": False, "prompt_answered": False, "reason": (
                f"UI automation is disabled by {windows.UI_AUTOMATION_ENV}, "
                f"and Altium asks for confirmation in a modal box that would "
                f"block the bridge until a person answers it, so nothing "
                f"was sent")}
        bridge = get_bridge()
        status = bridge.get_altium_status()
        pid = status.get("pid")
        if not pid:
            return {"success": False, "prompt_answered": False, "reason": (
                (status.get("reason") or "no single Altium process to answer "
                 "the Confirm box in") + ", so nothing was sent")}

        done = _threading.Event()
        state: dict[str, Any] = {"answered": False, "left": [], "reason": None}
        loop = _asyncio.get_running_loop()
        watcher = loop.run_in_executor(
            None, _answer_free_nets_prompt, pid, done, state)
        try:
            try:
                reply = await bridge.send_command_async(
                    "pcb.update_free_primitive_nets", {},
                    timeout=_FREE_NETS_TIMEOUT)
            except AltiumTimeoutError as exc:
                # The bridge's own dialog check can see the box before it is
                # answered and give up on the reply. If that box is ours,
                # still answer it so the bridge is free again.
                found = (getattr(exc, "details", None) or {}).get("dialogs") or {}
                listed = found.get("dialogs", []) if isinstance(found, dict) else []
                if not any((d.get("title") or "").strip() == _FREE_NETS_TITLE
                           for d in listed if isinstance(d, dict)):
                    raise
                for _ in range(100):
                    if state["answered"] or watcher.done():
                        break
                    await _asyncio.sleep(0.1)
                return {"success": False,
                        "prompt_answered": bool(state["answered"]),
                        "reason": (
                            "the bridge stopped waiting for the reply while "
                            "the Confirm box was up. "
                            + ("Yes was pressed afterwards, so the update "
                               "ran: read the nets back to see what changed"
                               if state["answered"] else
                               "The box could not be answered: "
                               + str(state["reason"] or "it was not found")))}
        finally:
            done.set()
            await watcher
        out = dict(reply) if isinstance(reply, dict) else {"reply": reply}
        out["prompt_answered"] = bool(state["answered"])
        if not state["answered"]:
            out["prompt_note"] = (state["reason"] or
                                  "no Confirm box for the update was seen")
        return out

    @mcp.tool()
    async def pcb_read_geometry(
        expect_file: str,
        section: str = "copper",
        nets: Optional[list[str]] = None,
        components: Optional[list[str]] = None,
        bounds: Optional[list[float]] = None,
        margin: float = 0,
        kinds: str = "",
        layer: str = "",
        selected: bool = False,
        routes_only: bool = False,
        include_neighbors: bool = False,
        bounds_only: bool = False,
        offset: int = 0,
        limit: int = 1500,
    ) -> dict[str, Any]:
        """Read a PCB window, named nets or components, one filtered page at a time.

        For a bus, give all nets in one call with routes_only=True. For
        nearby copper, give bounds and omit names, or use include_neighbors
        with names to mark targets. Read pads separately. This partial view
        cannot establish clearance, connectivity or complete board coverage.

        Args:
            expect_file: Absolute path of the focused .PcbDoc.
            section: copper, pads or components.
            nets: Exact net names for copper or pads, including internal spaces.
            components: Exact designators. On copper this means ownership,
                not tracks connected to a pad. Names and bounds intersect.
            bounds: Absolute [xmin, ymin, xmax, ymax] in session units.
                Includes intersecting bounding boxes, even at the edge.
            margin: Expand bounds by this distance on each side.
            kinds: Copper only. Comma list of track, arc, via, fill, region,
                polygon. Omit for all.
            layer: Copper only. One layer. Omit to include MultiLayer vias.
            selected: Copper only. Read selected objects only.
            routes_only: Fast direct track, arc and via members of nets.
                Excludes pours and footprint objects. Optional bounds.
            include_neighbors: Keep all objects of the section in the
                window across layers. Mark name matches with target=true.
            bounds_only: Return identity and bounding box without geometry.
            offset, limit: Count matching objects only. Use next_offset
                until more is false. Keep the board unchanged across pages.

        Returns:
            A partial page with raw Altium coordinates as in pcb_get_copper.
            Divide by coord_per_mil or coord_per_mm for the session unit.
            unknown_bounds counts included rows whose extents were unavailable.
        """
        try:
            return await read_geometry(
                get_bridge(), expect_file=expect_file, section=section,
                nets=nets, components=components, bounds=bounds, margin=margin,
                kinds=kinds, layer=layer, selected=selected, routes_only=routes_only,
                include_neighbors=include_neighbors, bounds_only=bounds_only,
                offset=offset, limit=limit)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}

    @mcp.tool()
    async def pcb_get_copper(
        kinds: str = "",
        layer: str = "",
        selected: bool = False,
        offset: int = 0,
        limit: int = 1500,
    ) -> dict[str, Any]:
        """Read the board's tracks, arcs, vias, regions, fills and pours with
        their geometry, a page at a time. Pours carry their outline in
        ``pts`` (``[x, y]`` per vertex, ``[x, y, cx, cy, r, a1, a2]`` where
        the edge is an arc). Unlike the other tools, lengths here are in
        Altium's internal units: divide by ``coord_per_mil`` in the reply
        (``coord_per_mm`` in a mm session).
        ``v`` is, per kind: track ``[x1, y1, x2, y2, width]``; arc ``[cx,
        cy, r, a1, a2, width]``; via ``[x, y, size, hole]`` with ``low``,
        ``high``, ``sizes`` per layer and its mask; fill ``[x1, y1, x2,
        y2, rotation]``. ``in_polygon``, ``pour`` and ``pour_net`` name the
        pour a piece was poured by.

        The fast bulk board reader: one layer of one kind reads in a
        second or two, where all copper of a busy board takes minutes.
        Narrow it with kinds and layer; every page walks the board again.

        Args:
            kinds: Comma list of track, arc, via, region, fill, polygon;
                read in that order. Empty reads every kind in one pass. An
                unknown kind is refused (BAD_KINDS).
            layer: One layer name, Mechanical17 and up included. Unknown is
                refused (UNKNOWN_LAYER) with the board's layer names.
            selected: Only the selected objects; offset and limit page
                through the selection.
            offset, limit: Paging; ``more`` says whether another page is
                left.

        Returns:
            ``copper`` (one entry per object: ``k`` its kind, ``layer``,
            ``net``, ``comp``, ``keepout`` and its geometry), ``offset``,
            ``count`` and ``more``.
        """
        if offset < 0 or limit <= 0:
            return {"ok": False, "reason": "offset is 0 or more and limit more than 0"}
        ask = {"section": "copper", "offset": str(offset), "limit": str(limit)}
        if kinds.strip():
            ask["kinds"] = kinds.strip()
        if layer.strip():
            ask["layer"] = layer.strip()
        if selected:
            ask["selected"] = "true"
        return await get_bridge().send_command_async("pcb.get_layout_model", ask)

    @mcp.tool()
    async def pcb_modify_polygon(
        index: Optional[int] = None,
        name: str = "",
        net: str = "",
        layer: str = "",
        hatch_style: str = "",
        remove_dead: Optional[bool] = None,
        remove_narrow_necks: Optional[bool] = None,
        remove_islands_by_area: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Modify a polygon pour's properties and its pour options.

        Name the pour by ``name``, ``index`` or both, from
        ``pcb_get_polygons``. Indices shift after every modify and repour,
        so prefer the name: a name alone must belong to exactly one pour
        (AMBIGUOUS_NAME lists the candidates); with an index too, the pour
        at that index must carry the name (POUR_CHANGED). Nothing here
        repours: run ``pcb_repour_polygons`` after (``repour_needed`` says
        so).

        Args:
            index: Polygon index (from pcb_get_polygons output).
            name: Polygon name, case ignored.
            net: New net; an unknown name goes to ``not_applied``.
            layer: New layer name.
            hatch_style: "Solid", "NoHatch", "45Degree" or "90Degree".
            remove_dead: Remove copper islands off the net. None leaves
                it unchanged, as for the next two.
            remove_narrow_necks: Remove necks under the threshold.
            remove_islands_by_area: Remove islands under the area
                threshold.

        Returns:
            ``modified`` (something changed), ``success``, ``index``
            (where the pour was), ``name`` (its name now), ``changed``,
            ``not_applied``, ``repour_needed``, ``note``.
        """
        refused = _pour_choice(index, name)
        if refused:
            return refused
        bridge = get_bridge()
        params: dict[str, Any] = _pour_params(index, name)
        if net:
            params["net"] = net
        if layer:
            params["layer"] = layer
        if hatch_style:
            params["hatch_style"] = hatch_style
        # Sent as words rather than omitted-when-false: False is a real
        # request to clear the flag, and `if remove_dead:` would drop it.
        if remove_dead is not None:
            params["remove_dead"] = "true" if remove_dead else "false"
        if remove_narrow_necks is not None:
            params["remove_narrow_necks"] = "true" if remove_narrow_necks else "false"
        if remove_islands_by_area is not None:
            params["remove_islands_by_area"] = (
                "true" if remove_islands_by_area else "false")
        result = await bridge.send_command_async("pcb.modify_polygon", params)
        return result

    @mcp.tool()
    async def pcb_place_3d_body(
        model_path: str,
        x: float = 0,
        y: float = 0,
        layer: str = "TopLayer",
        standoff_height: float = 0,
    ) -> dict[str, Any]:
        """Place a STEP model on the open PCB as a free 3D body (Place >
        3D Body > Generic STEP Model), not inside a component, e.g. a
        fixture, enclosure or device under test.
        Use this rather than ``lib_link_3d_model``, which writes into a
        library footprint, unless the model belongs to a part.

        Rotation cannot be set from here (``rotation_applied: false``);
        rotate in the editor.

        Args:
            model_path: absolute path to the .step / .stp file.
            x: X translation from the STEP's authored coordinates, in mils.
                Nonzero internal model coordinates are preserved.
            y: Y translation from the STEP's authored coordinates, in mils.
            layer: board layer to attach it to.
            standoff_height: additional model Z translation, in mils. Authored
                Z coordinates are preserved; this is not underside clearance.

        Returns:
            ``{"success", "model_path", "x", "y", "layer",
            "standoff_height", "standoff_applied", "rotation_applied",
            "note"}``; x and y are verified by the change in primitive
            bounds. ``position_verified`` reports that check; ``bounds``
            contains the placed outline bounds. No body X/Y member is used.
            This verifies XY only. ``standoff_applied`` reports a model Z write,
            not an independent Z readback; inspect the 3D view before use.
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "model_path": model_path,
            "x": _mils(x),
            "y": _mils(y),
            "layer": layer,
            "standoff_height": _mils(standoff_height),
        }
        return await bridge.send_command_async("pcb.place_3d_body", params)

    @mcp.tool()
    async def pcb_place_extruded_body(
        overall_height: float,
        points: Optional[list[Any]] = None,
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        standoff_height: float = 0,
        layer: str = "TopLayer",
        identifier: str = "",
        color: Optional[int] = None,
        opacity: Optional[float] = None,
    ) -> dict[str, Any]:
        """Place an extruded 3D body on the open PCB: an outline lifted
        from ``standoff_height`` to ``overall_height``.

        A clearance volume, an enclosure feature, or the body of a part
        with no STEP model (a STEP model is preferred when there is one).

        Args:
            overall_height: top of the body above the board, mils.
            points: outline ``[{x, y}]`` or ``[[x, y]]`` in mils, three or
                more vertices, decimals kept; or leave it out and give the
                rectangle x1, y1, x2, y2.
            x1, y1, x2, y2: opposite corners in mils when no points.
            standoff_height: underside above the board, mils (default 0).
            layer: the layer the body belongs to; a bottom layer makes it
                project from the bottom side.
            identifier: a name to find the body again by.
            color: Altium TColor integer.
            opacity: 0 (clear) to 1 (solid).

        Returns:
            ``placed``, ``outline``, ``standoff_height``,
            ``overall_height``, ``identifier`` and ``layer`` read back
            from the body, and ``*_applied`` for each optional property.
        """
        if not 0 <= standoff_height < overall_height:
            return {"ok": False,
                    "reason": "need 0 <= standoff_height < overall_height"}
        params: dict[str, Any] = {
            "overall_height": str(float(overall_height)),
            "standoff_height": str(float(standoff_height)),
            "layer": layer,
        }
        if points:
            try:
                pairs = [(float(p["x"]), float(p["y"])) if isinstance(p, dict)
                         else (float(p[0]), float(p[1])) for p in points]
            except (KeyError, IndexError, TypeError, ValueError):
                return {"ok": False,
                        "reason": "each point is {x, y} or [x, y] in mils"}
            if len(pairs) < 3:
                return {"ok": False,
                        "reason": "an outline needs three or more points"}
            params["points"] = "/".join(f"{x},{y}" for x, y in pairs)
        else:
            if x1 == x2 or y1 == y2:
                return {"ok": False,
                        "reason": "give points, or a rectangle with an area"}
            params.update({"x1": str(float(x1)), "y1": str(float(y1)),
                           "x2": str(float(x2)), "y2": str(float(y2))})
        if identifier:
            params["identifier"] = identifier
        if color is not None:
            params["color"] = str(int(color))
        if opacity is not None:
            params["opacity"] = str(min(max(float(opacity), 0.0), 1.0))
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_extruded_body", params)

    @mcp.tool()
    async def pcb_get_room_rules() -> dict[str, Any]:
        """Get all room-like rules (confinement constraint design rules).

        The confinement rules, not room objects. Bounds in mils.

        Returns:
            Dictionary with "room_rules" array (each with name, enabled, kind,
            scope_1, comment, x1, y1, x2, y2) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_room_rules", {})
        return result

    @mcp.tool()
    async def pcb_create_room(
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        components: str = "",
    ) -> dict[str, Any]:
        """Create a room for component grouping on the active PCB.

        Creates a confinement constraint rule that defines a rectangular
        region. Components can be assigned via scope expression.

        Args:
            name: Room name (e.g., "Power Section", "USB Block")
            x1: First corner X in mils
            y1: First corner Y in mils
            x2: Second corner X in mils
            y2: Second corner Y in mils
            components: Comma-separated component designators to confine
                (e.g., "U1,U2,R1,R2"). Optional; empty = applies to all.

        Returns:
            Dictionary with created status, name, coordinates, and scope
        """
        bridge = get_bridge()
        params: dict[str, Any] = {
            "name": name,
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
        }
        if components:
            params["components"] = components
        result = await _rule_edit("pcb_create_room", params, "pcb.create_room", params)
        return result

    @mcp.tool()
    async def pcb_get_board_statistics() -> dict[str, Any]:
        """Get comprehensive statistics for the active PCB board.

        Returns counts of all object types, total trace length, board
        dimensions, and layer count. Useful for design reviews and
        progress tracking.

        Returns:
            Dictionary with track_count, via_count, pad_count,
            component_count, fill_count, text_count, polygon_count,
            unrouted_connections, total_trace_length_mils (tracks
            and arcs on signal layers, pour hatching left out),
            board_width_mils, board_height_mils, board_area_sq_mils,
            layer_count, and board_name. ``unrouted_connections``
            counts stored ratsnest lines, which can be out of date;
            pcb_get_unrouted_nets re-derives them first.
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.get_board_statistics", {})
        return result

    @mcp.tool()
    async def pcb_export_coordinates() -> dict[str, Any]:
        """Export component placement coordinates formatted for pick-and-place (like `pcb_get_components`, but the pick-and-place shape: adds side, omits bbox detail).

        Returns designator, footprint, comment, position (x, y),
        rotation, layer, and side (Top/Bottom) for every component.
        Useful for manufacturing pick-and-place machine programming.

        Returns:
            Dictionary with "placements" array (each with designator,
            footprint, comment, x, y, rotation, layer, side) and "count"
        """
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.export_coordinates", {})
        return result

    @mcp.tool()
    async def pcb_create_diff_pair(
        positive_net: str,
        negative_net: str,
        name: str = "",
    ) -> dict[str, Any]:
        """Create a differential pair object from two existing nets.

        Both nets must exist on the board, and the name must be free: one
        already used is refused (EXISTS).

        A pair made only on the board is removed by the next schematic
        sync. To keep it, define it in the schematic too: net names ending
        _P/_N with a DifferentialPair directive (sch_add_directive).

        Args:
            positive_net: Positive-side net name (e.g. "USB_DP")
            negative_net: Negative-side net name (e.g. "USB_DM")
            name: Optional diff-pair name (defaults to "<pos>_<neg>")

        Returns:
            Dictionary confirming creation with name, positive_net, negative_net
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.create_diff_pair",
            {
                "positive_net": positive_net,
                "negative_net": negative_net,
                "name": name,
            },
        )
        if isinstance(result, dict) and result.get("success", True) is not False:
            result.setdefault("note", (
                "board-only: the next schematic sync removes this pair unless "
                "the schematic defines it too (DifferentialPair directive on "
                "_P/_N nets)"))
        return result

    @mcp.tool()
    async def pcb_place_region(
        x1: float = 0,
        y1: float = 0,
        x2: float = 0,
        y2: float = 0,
        layer: str = "TopLayer",
        net: str = "",
        points: Optional[list[Any]] = None,
        name: str = "",
    ) -> dict[str, Any]:
        """Place a solid copper region on a rectangle or a polygon outline.

        A solid shape, connected only if given a net. For a ground pour
        use pcb_place_polygon_rect.

        Args:
            x1, y1, x2, y2: Opposite corners in mils (any order); not used
                when points is given
            layer: Copper or mech layer (default "TopLayer")
            net: Optional net assignment
            points: Optional outline, ``[{x, y}]`` (or ``[[x, y]]``) in
                mils, three or more vertices in order, decimals kept; the
                outline closes by itself. A vertex given as ``{x, y, sweep}``
                (or ``[x, y, sweep]``) makes the edge from it to the next a
                true arc of ``sweep`` degrees, counterclockwise when
                positive, as in lib_add_footprint_regions
            name: Optional region Name, a tag to find the region again by
                (``obj_query`` filter ``Name=...``); avoid ``=`` and ``|``,
                which split a filter

        Returns:
            Dictionary confirming the region placement, with the ``name``
            read back from the region; with points, also ``vertices`` and
            ``points``, the outline read back from the placed region in mils;
            with arcs, ``arc_edges`` and ``shape``, ``[x, y, sweep]`` per
            vertex read back
        """
        params: dict[str, Any] = {
            "x1": str(x1),
            "y1": str(y1),
            "x2": str(x2),
            "y2": str(y2),
            "layer": layer,
            "net": net,
        }
        if points:
            try:
                verts = [(float(p["x"]), float(p["y"]), float(p.get("sweep") or 0))
                         if isinstance(p, dict)
                         else (float(p[0]), float(p[1]),
                               float(p[2]) if len(p) > 2 else 0.0)
                         for p in points]
            except (KeyError, IndexError, TypeError, ValueError):
                return {"ok": False,
                        "reason": "each point is {x, y} or [x, y] in mils, "
                                  "with an optional sweep"}
            if len(verts) < 3:
                return {"ok": False,
                        "reason": "an outline needs three or more points"}
            params["points"] = "/".join(f"{x},{y}" for x, y, _ in verts)
            # The same arc form lib_add_footprint_regions sends (#119).
            arcs: list[str] = []
            for k, (x, y, sweep) in enumerate(verts):
                if not sweep:
                    continue
                nx, ny, _ = verts[(k + 1) % len(verts)]
                arc = _edge_arc(x, y, nx, ny, sweep)
                if isinstance(arc, str):
                    return {"ok": False, "reason": f"point {k}: {arc}"}
                cx, cy, r, a1, a2 = arc
                arcs.append(f"{k + 1},{format_length(cx)},{format_length(cy)},"
                            f"{format_length(r)},{_angle_text(a1)},{_angle_text(a2)}")
            if arcs:
                params["arcs"] = "/".join(arcs)
        if name:
            params["name"] = name
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_region", params)

    @mcp.tool()
    async def pcb_get_dimensions(index: int = -1, pieces: bool = False) -> dict[str, Any]:
        """Read the board's dimensions: kind, position, references, callouts.

        Each dimension's ``references`` say whether Altium bound that end to
        a board object (``bound``: it follows the pad or arc when that
        moves). ``texts`` are the callouts as drawn. Kinds: linear, angular,
        radial, leader, datum, baseline, center, original, linear_diameter,
        radial_diameter, each with its own values (angle, size, radius,
        sector, label, shape, text_locations).

        Args:
            index: One dimension by its index; -1 (default) reads all.
            pieces: Also list the tracks, arcs and texts it is drawn from.

        Returns:
            ``count`` (dimensions on the board) and ``dimensions``.
        """
        params = {"index": str(int(index))}
        if pieces:
            params["pieces"] = "true"
        return await get_bridge().send_command_async("pcb.get_dimensions", params)

    @mcp.tool()
    async def pcb_dimension_bindings() -> dict[str, Any]:
        """Which dimensions have ends bound to board objects.

        A bound end follows its pad or arc when that moves. pcb_edit_dimension
        refuses to change a bound dimension's geometry unless told to unbind
        it, after which it no longer follows. A radial or diameter is bound
        to its arc and is never unbound (free, it reads 0).

        Returns:
            ``bound``: each bound dimension's index, kind, x, y and how many
            of its references are bound; ``count`` dimensions on the board.
        """
        reply = await get_bridge().send_command_async(
            "pcb.get_dimensions", {"index": "-1", "bound_only": "true"})
        if not isinstance(reply, dict) or "dimensions" not in reply:
            return reply
        bound = [{"index": d.get("index"), "kind": d.get("kind"), "x": d.get("x"),
                  "y": d.get("y"),
                  "bound_references": sum(1 for r in d.get("references", [])
                                          if r.get("bound"))}
                 for d in reply["dimensions"]]
        return {"count": reply.get("count"), "bound": bound}

    @mcp.tool()
    async def pcb_create_dimension(
        kind: str,
        points: list,
        layer: str = "TopOverlay",
        angle: float = 0,
        offset: float = 300,
        spacing: float = 300,
        label: str = "",
        shape: str = "none",
        radius: Optional[float] = None,
        sector: int = 1,
        size: Optional[float] = None,
        text_height: Optional[float] = None,
        line_width: Optional[float] = None,
        unit: str = "",
        precision: Optional[int] = None,
        prefix: Optional[str] = None,
        suffix: Optional[str] = None,
    ) -> dict[str, Any]:
        """Draw a measuring dimension from points: Altium works out the value.

        Its ends are FREE points: they do not follow a pad that moves later
        (a script cannot bind them; dragging an end onto a pad in Altium
        does). A radial needs that binding (free, it draws 0), so a radius
        is drawn as a leader from the arc labelled "R <radius>": right when
        placed, not following the arc after. A diameter is refused.

        Args:
            kind: linear, angular, radial, leader, datum, baseline, center,
                original.
            points: [x, y] pairs. linear: the two points. angular: vertex,
                one point on each line. radial: the arc's centre, and the
                point on the arc to call out from unless radius is given.
                leader: tip, bends, end. datum: origin, then each point.
                baseline: base, then each point. center: the centre.
                original: start, end.
            layer: Layer to draw on (default TopOverlay).
            angle: Measuring direction in degrees (linear, datum, baseline;
                the cross's turn on a center).
            offset: How far the line (linear), callout row (datum) or first
                line (baseline) sits from the points.
            spacing: Distance between a baseline's lines.
            label, shape: A leader's text and frame (none, round, square).
            radius, sector: An angular's arc radius and which of the four
                angles (1-4); the radius a radial calls out.
            size: A center mark's size.
            text_height, line_width, unit (mil, mm, deg), precision,
                prefix, suffix: The callout's style.

        Returns:
            ``created`` and the new ``dimension`` as pcb_get_dimensions
            reads it (its ``index`` for pcb_edit_dimension).
        """
        try:
            params = dimensions.params_for(kind, points, angle=angle, offset=offset,
                                           spacing=spacing, radius=radius,
                                           label_unit=unit, label_precision=precision)
            params.update(_dimension_values(
                angle=angle, label=label or None,
                shape=shape if kind.strip().lower() == "leader" else None,
                sector=sector if kind.strip().lower() == "angular" else None,
                size=size if size is not None else (
                    100 if kind.strip().lower() == "center" else None),
                text_height=text_height, line_width=line_width, unit=unit,
                precision=precision, prefix=prefix, suffix=suffix))
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        params["layer"] = layer
        reply = await get_bridge().send_command_async("pcb.create_dimension", params)
        if kind.strip().lower() == "radial" and isinstance(reply, dict) \
                and reply.get("created"):
            reply["note"] = ("drawn as a leader labelled with the radius: Altium "
                             "binds a radial dimension to an arc only when it is "
                             "placed by hand, so this label does not follow the "
                             "arc if its radius changes")
        return reply

    @mcp.tool()
    async def pcb_edit_dimension(
        index: int,
        x: float,
        y: float,
        keep_bindings: bool = True,
        points: Optional[list] = None,
        dx: float = 0,
        dy: float = 0,
        angle: Optional[float] = None,
        offset: Optional[float] = None,
        spacing: Optional[float] = None,
        label: Optional[str] = None,
        shape: Optional[str] = None,
        radius: Optional[float] = None,
        sector: Optional[int] = None,
        size: Optional[float] = None,
        text_height: Optional[float] = None,
        line_width: Optional[float] = None,
        unit: Optional[str] = None,
        precision: Optional[int] = None,
        prefix: Optional[str] = None,
        suffix: Optional[str] = None,
    ) -> dict[str, Any]:
        """Change a dimension: its points, position, angle or style.

        A dimension with ends bound to board objects (pcb_dimension_bindings)
        is refused for geometry changes while keep_bindings is true. With
        keep_bindings=false its ends are unbound first: it is then drawn as
        before but no longer follows the pad or arc it was bound to (fine
        when the drawing is redone by a tool anyway; rebind by dragging an
        end onto the object in Altium). keep_bindings=false alone just
        unbinds. A radial or diameter keeps its arc: only style changes.

        Args:
            index, x, y: The dimension, as pcb_get_dimensions gives it; x, y
                must still match (a stale index is refused).
            keep_bindings: False unbinds bound ends (see above).
            points: New points, as pcb_create_dimension takes them.
            dx, dy: Move the whole dimension.
            angle, offset, spacing, label, shape, radius, sector, size,
                text_height, line_width, unit, precision, prefix, suffix:
                As in pcb_create_dimension.

        Returns:
            ``edited``, ``unbound`` (references released) and the
            ``dimension`` as read afterwards.
        """
        params: dict[str, str] = {"index": str(int(index)), "x": format_length(x),
                                  "y": format_length(y)}
        if not keep_bindings:
            params["keep_bindings"] = "false"
        try:
            if points is not None:
                current = await get_bridge().send_command_async(
                    "pcb.get_dimensions", {"index": str(int(index))})
                found = (current or {}).get("dimensions") or []
                if not found:
                    return {"ok": False, "reason": f"no dimension at index {index}"}
                kind = found[0].get("kind", "")
                use_angle = angle if angle is not None else float(found[0].get("angle") or 0)
                geo = dimensions.params_for(kind, points, angle=use_angle, offset=offset,
                                            spacing=spacing, radius=radius)
                geo.pop("kind", None)
                params.update(geo)
            params.update(_dimension_values(
                angle=angle, label=label, shape=shape, sector=sector, size=size,
                radius=radius if points is None else None, text_height=text_height,
                line_width=line_width, unit=unit or "", precision=precision,
                prefix=prefix, suffix=suffix))
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        if dx:
            params["dx"] = format_length(dx)
        if dy:
            params["dy"] = format_length(dy)
        return await get_bridge().send_command_async("pcb.edit_dimension", params)

    @mcp.tool()
    async def pcb_place_pad(
        x: float,
        y: float,
        name: str = "",
        net: str = "",
        shape: str = "round",
        x_size: Optional[float] = None,
        y_size: Optional[float] = None,
        hole_size: float = 0,
        layer: str = "TopLayer",
        units: str = "mil",
    ) -> dict[str, Any]:
        """Place a standalone pad on the active PCB.

        Not part of any component. Use for fiducials, test points,
        mounting holes. Set hole_size=0 for surface-mount pads,
        nonzero for through-hole. For many pads ``pcb_place_pads``
        takes the list and resolves each layer and net once.

        Args:
            x, y: Position in mils
            name: Pad designator / label (optional)
            net: Net to connect to (optional); one the board does not
                have is refused and nothing is placed
            shape: "round" (default) / "rect" / "oct", or spelled out as
                the library tools take them ("rectangular", "octagonal").
                Any other word is refused.
            x_size, y_size: Pad dimensions (default 60 mil)
            hole_size: Drill diameter (0 = SMD)
            layer: Copper layer (default "TopLayer")
            units: "mil" (default) or "mm", for the position and every
                size, kept exact rather than rounded to whole mils.

        Returns:
            Dictionary confirming pad placement
        """
        if normalise_units(units) is None:
            return {"error": f"units must be 'mil' or 'mm', not {units!r}"}
        params: dict[str, Any] = {
            "x": format_length(x),
            "y": format_length(y),
            "name": name,
            "net": net,
            "shape": shape,
            "x_size": format_length(
                length_in(units, 60) if x_size is None else x_size),
            "y_size": format_length(
                length_in(units, 60) if y_size is None else y_size),
            "hole_size": format_length(hole_size),
            "layer": layer,
        }
        if normalise_units(units) == "mm":
            params["units"] = "mm"
        bridge = get_bridge()
        result = await bridge.send_command_async("pcb.place_pad", params)
        return result

    @mcp.tool()
    async def pcb_place_components(
        placements: list[dict[str, Any]],
        board_path: str = "",
    ) -> dict[str, Any]:
        """Place one or many footprints from PcbLibs onto the board in ONE call.

        The unattended stand-in for the ECO (which always raises a modal):
        one Altium transaction for the whole list.

        Per part: **geometry only** (no ``unique_id`` / ``pad_nets``)
        leaves pads unconnected; **synced** (both) stamps the schematic
        UniqueId so a later ECO matches the part, and sets each pad's net.
        Read ``unique_id`` with ``obj_query`` (``eSchComponent``,
        "Designator.Text,UniqueId") and ``pad_nets`` from
        ``proj_get_connectivity_many``.

        Args:
            placements: List of placement dicts, each with:
                footprint (required), library_path (required, .PcbLib),
                x, y (mils, decimals kept), designator, lib_reference, comment,
                rotation, layer, unique_id, and pad_nets
                (``{pad_name: net_name}``); omit unique_id/pad_nets for
                geometry-only, include them for a synced placement.
                The designator and comment texts: ``name_shown`` /
                ``comment_shown`` (bool), then optionally ``_layer``,
                ``_height``, ``_stroke`` (mils), ``_angle``, ``_mirror``
                (bool) and ``_x``, ``_y`` (mils, where the middle of the
                text lands), e.g. ``name_height``. Without ``*_shown`` the
                text keeps the footprint's defaults.
            board_path: Absolute .PcbDoc path to place onto (optional).

        Returns:
            Dict with ``placed`` (count), ``failed`` (count), ``total``,
            ``missing_footprints`` (footprints the library did not give;
            those parts are not placed), ``label_layers_unknown`` (texts
            whose layer was not found), ``skipped`` (the entries without a
            footprint or a library_path, by their place in the list).
        """
        unread = unread_keys(placements, _PART_KEYS, "placements")
        if unread:
            return {"error": "UNREAD_KEYS", "reason": unread, "placed": 0}
        recs: list[str] = []
        skipped: list[int] = []
        for i, p in enumerate(placements):
            fp = str(p.get("footprint", "")).strip()
            lib = str(p.get("library_path", "")).strip()
            if not fp or not lib:
                skipped.append(i)
                continue
            fields = [f"footprint=={fp}", f"library_path=={lib}"]
            for key in ("lib_reference", "designator", "comment",
                        "layer", "unique_id"):
                v = str(p.get(key, "") or "").strip()
                if v:
                    fields.append(f"{key}=={v}")
            fields.append(f"x=={_mils(p.get('x', 0))}")
            fields.append(f"y=={_mils(p.get('y', 0))}")
            if p.get("rotation") is not None:
                fields.append(f"rotation=={p.get('rotation')}")
            for text in ("name", "comment"):
                if p.get(f"{text}_shown") is None:
                    continue
                for part in _LABEL_FIELDS:
                    v = p.get(f"{text}_{part}")
                    if v is None or v == "":
                        continue
                    if isinstance(v, bool):
                        v = "1" if v else "0"
                    elif part in ("x", "y", "height", "stroke"):
                        v = _mils(v)
                    fields.append(f"{text}_{part}=={str(v).strip()}")
            pn = p.get("pad_nets")
            if pn:
                pn_str = "|".join(
                    f"{str(k).strip()}={str(v).strip()}"
                    for k, v in pn.items()
                    if str(k).strip() and str(v).strip()
                )
                if pn_str:
                    fields.append(f"pad_nets=={pn_str}")
            recs.append(";;".join(fields))

        if not recs:
            return {"error": "No valid placements (need footprint + "
                    "library_path)", "placed": 0, "skipped": skipped}

        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.place_components",
            {"placements": "~~".join(recs), "board_path": board_path},
        )
        if skipped and isinstance(result, dict):
            result["skipped"] = skipped
        return result

    @mcp.tool()
    async def pcb_distribute_components(
        designators: str,
        axis: str = "x",
        start: float = 0,
        end: float = 1000,
    ) -> dict[str, Any]:
        """Evenly space components along an axis.

        Moves each named component so its X (or Y) coordinate lands at
        equally-spaced stops from `start` to `end`. Order follows the
        designators list, designators="R1,R2,R3" with start=0 end=200
        places R1 at 0, R2 at 100, R3 at 200 on the chosen axis. Y (or X)
        is untouched.

        Args:
            designators: Comma-separated list of component designators
            axis: "x" or "y" (default "x")
            start: First position, in the session's unit
            end: Last position, in the session's unit

        Returns:
            Dictionary with distribution result
        """
        bridge = get_bridge()
        result = await bridge.send_command_async(
            "pcb.distribute_components",
            {
                "designators": designators,
                "axis": axis,
                "start": _mils(start),
                "end": _mils(end),
            },
        )
        return result

    @mcp.tool()
    async def pcb_get_rule_properties(name: str) -> dict[str, Any]:
        """Read a named PCB design rule: name, rule_kind, enabled,
        priority, and a ``descriptor`` string holding the constraint
        values as Altium words them, e.g.
        ``"Clearance Constraint (Gap=0.127mm) (All),(All)"``. Parse it
        for numbers.

        To CHANGE a constraint use ``pcb_set_rule_properties``;
        ``obj_modify`` reports a match and changes nothing.

        A clearance-family rule also returns ``gap_mm`` from the rule
        itself; for Board Outline Clearance the descriptor says
        ``Gap=0mil`` whatever the rule holds, so read ``gap_mm``.

        Args:
            name: Design rule name (e.g., "Clearance", "Width", "RoutingVias").

        Returns:
            Dict with name, rule_kind, enabled, drc_enabled (the rule's
            Enabled box: false, no check uses it), priority, descriptor,
            scope_1, scope_2 and comment; gap_mm for a clearance-family
            rule; ``object_clearances`` (mils by pair of object kinds,
            such as ``"Track-SMDPad"``) for a Clearance rule; and
            ``clearance_to_exposed_copper`` for a Silk To Solder Mask
            Clearance rule.
        """
        bridge = get_bridge()
        return await bridge.send_command_async(
            "pcb.get_rule_properties", {"name": name}
        )

    @mcp.tool()
    async def pcb_set_rule_properties(
        name: str,
        enabled: bool | None = None,
        scope1: str | None = None,
        scope2: str | None = None,
        comment: str | None = None,
        priority: int | None = None,
        gap_mils: int | None = None,
        gap_mm: float | None = None,
        min_width_mils: float | None = None,
        max_width_mils: float | None = None,
        favored_width_mils: float | None = None,
        min_width_mm: float | None = None,
        max_width_mm: float | None = None,
        favored_width_mm: float | None = None,
        connect_style: str | None = None,
        relief_width_mils: float | None = None,
        relief_width_mm: float | None = None,
        air_gap_mils: float | None = None,
        air_gap_mm: float | None = None,
        entries: int | None = None,
        relief_angle: int | None = None,
        relief_expansion_mils: float | None = None,
        dp_min_gap_mils: float | None = None,
        dp_max_gap_mils: float | None = None,
        dp_preferred_gap_mils: float | None = None,
        dp_min_gap_mm: float | None = None,
        dp_max_gap_mm: float | None = None,
        dp_max_uncoupled_length_mils: float | None = None,
        dp_preferred_gap_mm: float | None = None,
        dp_impedance_driven: bool | None = None,
        dp_min_impedance: float | None = None,
        dp_max_impedance: float | None = None,
        dp_preferred_impedance: float | None = None,
        height_min_mils: float | None = None,
        height_max_mils: float | None = None,
        height_preferred_mils: float | None = None,
        vertical_gap_mils: float | None = None,
        show_distances: bool | None = None,
        collision_check_mode: int | None = None,
        corner_min_setback_mils: float | None = None,
        corner_max_setback_mils: float | None = None,
        antenna_tolerance_mils: float | None = None,
        object_clearances_mils: dict[str, float] | None = None,
        clearance_to_exposed_copper: bool | None = None,
        fanout_style: int | None = None,
        fanout_direction: int | None = None,
        bga_fanout_direction: int | None = None,
        bga_via_mode: int | None = None,
        fanout_via_grid_mils: float | None = None,
        width_impedance_driven: bool | None = None,
        width_min_impedance: float | None = None,
        width_max_impedance: float | None = None,
        width_preferred_impedance: float | None = None,
        check_connected_copper: bool | None = None,
        min_hole_size_mils: float | None = None,
        max_hole_size_mils: float | None = None,
        min_via_size_mils: float | None = None,
        max_via_size_mils: float | None = None,
        preferred_via_size_mils: float | None = None,
        min_via_hole_mils: float | None = None,
        max_via_hole_mils: float | None = None,
        preferred_via_hole_mils: float | None = None,
        testpoint: dict[str, Any] | None = None,
        min_length_mils: float | None = None,
        max_length_mils: float | None = None,
        min_signal_impedance_ohms: float | None = None,
        max_signal_impedance_ohms: float | None = None,
        max_flight_time_ns: float | None = None,
        matched_tolerance_mils: float | None = None,
        matched_tolerance_ps: float | None = None,
        matched_target: str | None = None,
        matched_mode: str | None = None,
    ) -> dict[str, Any]:
        """Update metadata AND constraint values of a named PCB design rule.

        Pass only what should change. Constraint fields by rule kind:
        clearance kinds (Clearance, ComponentClearance, HoleToHole,
        BoardOutline, MinimumSolderMaskSliver, SilkToSolderMaskClearance,
        SilkToSilkClearance): ``gap_mils`` or ``gap_mm`` (0.2 mm cannot
        be said in whole mils); Width: the three width fields, every layer;
        HoleSize: the hole fields; Routing Via: the via size and hole
        fields, checked as a set (min <= preferred <= max, diameter >
        hole). Writes are read back: ``gap_written``, ``via_sizes_written``
        and ``properties_updated`` count only what took. A template-mode
        via rule keeps its templates (``via_note``). Rules keep their
        places (``priority_kept``); ``priority`` (1 = first) moves this one.

        Args:
            name: Rule name to update.
            enabled: The rule's Enabled box in the Rules editor: off, no
                check uses it. Read back as ``drc_enabled`` in the reply;
                ``enabled_not_applied`` when Altium did not take it.
            scope1 / scope2: Rule scope query expressions. A comparison
                joined by And/Or/Xor/Not must be bracketed
                (``"IsPad And (HoleSize > 3)"``) or joined with ``&&``;
                an unbracketed one is refused before anything is sent.
            comment: Free-form comment.
            gap_mils: Clearance gap (a sliver rule: the sliver width).
            min_width_mils / max_width_mils / favored_width_mils:
                Width values, every layer; decimals allowed. The *_mm forms are exact (0.09 mm is 3.543 mil).
                On a Differential Pairs Routing rule (kind 51) they set the
                pair's track widths.
            dp_min_gap_mils / dp_max_gap_mils / dp_preferred_gap_mils and
                the *_mm forms: a Differential Pairs Routing rule's gaps,
                every layer. Read back in ``diff_pair_descriptor``.
            dp_max_uncoupled_length_mils: a pair rule's longest uncoupled run.
            dp_impedance_driven, dp_min/max/preferred_impedance (ohms):
                a pair rule follows an impedance profile. Read back in
                ``impedance`` / ``impedance_not_applied``.
            height_min_mils / height_max_mils / height_preferred_mils: a
                Height rule's part height limits.
            vertical_gap_mils, show_distances, collision_check_mode
                (Altium's number): a Component Clearance rule.
            corner_min_setback_mils / corner_max_setback_mils: a Routing
                Corners rule's setbacks.
            antenna_tolerance_mils: a Net Antennae rule's tolerance.
            object_clearances_mils: a Clearance rule's table by object
                kind, ``{"Track-SMDPad": 4, "Text-*": 3.5}``; kinds Track,
                Arc, SMDPad, THPad, Via, Fill, Poly, Region, Text, ``*``.
            clearance_to_exposed_copper: a Silk To Solder Mask rule
                measures to exposed copper (True) or mask openings (False).
            fanout_style, fanout_direction, bga_fanout_direction,
                bga_via_mode (Altium's numbers) and fanout_via_grid_mils:
                a Fanout Control rule.
            width_impedance_driven, width_min_impedance /
                width_max_impedance / width_preferred_impedance (ohms) and
                check_connected_copper: a Width rule;
                matched_tolerance_mils or matched_tolerance_ps (one:
                it sets length or delay units), matched_target (a net or
                xSignal, "" for none), matched_mode ("group" or
                "within_pair"): a Matched Lengths rule.
                These settings are read back in ``settings``; any that did
                not take is in ``settings_not_applied``. A setting for a
                rule of another kind is refused.
            connect_style: Polygon Connect (kind 20) or Power Plane Connect
                (kind 6) rule: "relief", "direct" or "none". Confirmed from
                the rule's own descriptor (``connect_style_confirmed``).
            relief_width_mils / relief_width_mm, air_gap_mils / air_gap_mm,
                entries (2 or 4), relief_angle (45 or 90 degrees, polygon only),
                relief_expansion_mils (plane only): the relief's settings.
            min_hole_size_mils / max_hole_size_mils: HoleSize limits.
            min_length_mils / max_length_mils, min_signal_impedance_ohms /
                max_signal_impedance_ohms, max_flight_time_ns: Length,
                Impedance and Flight Time limits, read back in limits;
                one that did not hold is named in limits_note.
            testpoint: a Testpoint Style rule's settings by name:
                min/max/preferred_size_mils, min/max/preferred_hole_mils,
                grid_mils, grid_tolerance_mils, min_spacing_mils,
                body_clearance_mils, edge_clearance_mils, under_component,
                use_grid. Read back in ``settings``.

        Returns:
            Dict with name, rule_kind, and properties_updated count.
        """
        for given in (scope1, scope2):
            refusal = _scope_refusal(given, properties_updated=0) if given else None
            if refusal:
                return refusal
        params: dict[str, Any] = {"name": name}
        if priority is not None:
            if isinstance(priority, bool) or not isinstance(priority, int) or priority < 1:
                return {"ok": False, "reason": "priority counts from 1 (1 = first of its kind)",
                        "properties_updated": 0}
            params["priority"] = str(priority)
        for key, value in [
            ("scope1", scope1),
            ("scope2", scope2),
            ("comment", comment),
            ("gap_mils", gap_mils),
            ("gap_mm", gap_mm),
            ("min_width_mils", min_width_mils),
            ("max_width_mils", max_width_mils),
            ("favored_width_mils", favored_width_mils),
            ("min_width_mm", min_width_mm),
            ("max_width_mm", max_width_mm),
            ("favored_width_mm", favored_width_mm),
            ("connect_style", connect_style),
            ("relief_width_mils", relief_width_mils),
            ("relief_width_mm", relief_width_mm),
            ("air_gap_mils", air_gap_mils),
            ("air_gap_mm", air_gap_mm),
            ("entries", entries),
            ("relief_angle", relief_angle),
            ("relief_expansion_mils", relief_expansion_mils),
            ("dp_min_gap_mils", dp_min_gap_mils),
            ("dp_max_gap_mils", dp_max_gap_mils),
            ("dp_preferred_gap_mils", dp_preferred_gap_mils),
            ("dp_min_gap_mm", dp_min_gap_mm),
            ("dp_max_gap_mm", dp_max_gap_mm),
            ("dp_preferred_gap_mm", dp_preferred_gap_mm),
            ("dp_max_uncoupled_length_mils", dp_max_uncoupled_length_mils),
            ("min_hole_size_mils", min_hole_size_mils),
            ("max_hole_size_mils", max_hole_size_mils),
            ("min_via_size_mils", min_via_size_mils),
            ("max_via_size_mils", max_via_size_mils),
            ("preferred_via_size_mils", preferred_via_size_mils),
            ("min_via_hole_mils", min_via_hole_mils),
            ("max_via_hole_mils", max_via_hole_mils),
            ("preferred_via_hole_mils", preferred_via_hole_mils),
            ("dp_min_impedance", dp_min_impedance),
            ("dp_max_impedance", dp_max_impedance),
            ("dp_preferred_impedance", dp_preferred_impedance),
            ("height_min_mils", height_min_mils),
            ("height_max_mils", height_max_mils),
            ("height_preferred_mils", height_preferred_mils),
            ("vertical_gap_mils", vertical_gap_mils),
            ("collision_check_mode", collision_check_mode),
            ("corner_min_setback_mils", corner_min_setback_mils),
            ("corner_max_setback_mils", corner_max_setback_mils),
            ("antenna_tolerance_mils", antenna_tolerance_mils),
            ("fanout_style", fanout_style),
            ("fanout_direction", fanout_direction),
            ("bga_fanout_direction", bga_fanout_direction),
            ("bga_via_mode", bga_via_mode),
            ("fanout_via_grid_mils", fanout_via_grid_mils),
            ("width_min_impedance", width_min_impedance),
            ("width_max_impedance", width_max_impedance),
            ("width_preferred_impedance", width_preferred_impedance),
            ("min_length_mils", min_length_mils),
            ("max_length_mils", max_length_mils),
            ("min_signal_impedance_ohms", min_signal_impedance_ohms),
            ("max_signal_impedance_ohms", max_signal_impedance_ohms),
            ("max_flight_time_ns", max_flight_time_ns),
            ("matched_tolerance_mils", matched_tolerance_mils),
            ("matched_tolerance_ps", matched_tolerance_ps),
        ]:
            if value is not None:
                params[key] = str(value)
        for key in ("dp_min_impedance", "dp_max_impedance", "dp_preferred_impedance",
                    "width_min_impedance", "width_max_impedance",
                    "width_preferred_impedance", "min_signal_impedance_ohms",
                    "max_signal_impedance_ohms", "max_flight_time_ns"):
            if key in params and float(params[key]) <= 0:
                unit = "ns" if key == "max_flight_time_ns" else "ohms"
                return {"ok": False, "reason": f"{key} is more than 0 {unit}"}
        if enabled is not None:
            params["enabled"] = "true" if enabled else "false"
        for key in ("height_min_mils", "height_max_mils", "height_preferred_mils",
                    "vertical_gap_mils", "corner_min_setback_mils",
                    "corner_max_setback_mils", "antenna_tolerance_mils",
                    "fanout_via_grid_mils", "collision_check_mode", "fanout_style",
                    "fanout_direction", "bga_fanout_direction", "bga_via_mode",
                    "min_length_mils", "max_length_mils",
                    "dp_max_uncoupled_length_mils"):
            if key in params and float(params[key]) < 0:
                return {"ok": False, "reason": f"{key} is 0 or more"}
        for key in ("matched_tolerance_mils", "matched_tolerance_ps"):
            if key in params and float(params[key]) <= 0:
                return {"ok": False, "reason": f"{key} is more than 0"}
        if matched_tolerance_mils is not None and matched_tolerance_ps is not None:
            return {"ok": False, "reason": "give matched_tolerance_mils or "
                    "matched_tolerance_ps, not both: a rule uses one unit"}
        if matched_target is not None:
            if matched_target.strip():
                params["matched_target"] = matched_target.strip()
            else:
                params["matched_no_target"] = "true"
        # Altium stores the relief angle as one of two values; any other
        # number written there corrupts the rule.
        if relief_angle is not None:
            if isinstance(relief_angle, bool) or relief_angle not in RELIEF_ANGLES:
                return {"ok": False, "reason": "relief_angle is 45 or 90 (degrees)"}
            params["relief_angle"] = str(int(relief_angle))
        if object_clearances_mils is not None:
            spec, problem = clearance_table_spec(object_clearances_mils)
            if problem:
                return {"ok": False, "reason": problem}
            params["object_clearances"] = spec
        if matched_mode is not None:
            if matched_mode not in MATCH_MODES:
                return {"ok": False, "reason": "matched_mode is "
                        + " or ".join(repr(m) for m in MATCH_MODES)}
            params["matched_mode"] = matched_mode
        for key, value in (("width_impedance_driven", width_impedance_driven),
                           ("check_connected_copper", check_connected_copper),
                           ("clearance_to_exposed_copper", clearance_to_exposed_copper)):
            if value is not None:
                params[key] = "true" if value else "false"
        if show_distances is not None:
            params["show_distances"] = "true" if show_distances else "false"
        if dp_impedance_driven is not None:
            params["dp_impedance_driven"] = "true" if dp_impedance_driven else "false"
        for key, value in (testpoint or {}).items():
            if key not in _TESTPOINT_SETTINGS:
                return {"ok": False, "reason": f"testpoint has no setting {key}; it takes "
                        + ", ".join(_TESTPOINT_SETTINGS)}
            if _TESTPOINT_SETTINGS[key]:
                if not isinstance(value, bool):
                    return {"ok": False, "reason": f"testpoint {key} is True or False"}
                params["testpoint_" + key] = "true" if value else "false"
            else:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                    return {"ok": False, "reason": f"testpoint {key} is a length of 0 or more"}
                params["testpoint_" + key] = repr(float(value))
        # Nothing to change: answered here, so the board is not marked
        # edited by a call that wrote nothing.
        if set(params) <= {"name"}:
            return {"ok": False, "reason": "give at least one rule property to change",
                    "properties_updated": 0}

        result = await _rule_edit("pcb_set_rule_properties", params,
                                  "pcb.set_rule_properties", params)
        if (relief_angle is not None and isinstance(result, dict)
                and result.get("relief_angle_confirmed") is False):
            result["ok"] = False
            result["reason"] = (
                f"relief_angle {int(relief_angle)} was written but the rule does not "
                "read it back; its descriptor is in connect_descriptor")
        if isinstance(result, dict) and priority is None:
            # An edit that reorders rules changes which one applies.
            moved = [c for c in result.get("rule_changes") or []
                     if isinstance(c, dict) and c.get("change") == "priority"]
            if moved:
                result["priority_warning"] = (
                    "the edit changed the order of rules: " + ", ".join(
                        f"{c.get('rule')} {c.get('before')} -> {c.get('after')}"
                        for c in moved)
                    + ". The rule that applies may have changed; check it "
                    "with pcb_find_dominant_rule.")
        return result

    @mcp.tool()
    async def pcb_place_embedded_board(
        child_path: str,
        x: float,
        y: float,
        rows: int = 1,
        cols: int = 1,
        row_spacing_mils: float = 0,
        col_spacing_mils: float = 0,
        mirror: bool = False,
        layer: str = "TopLayer",
        rotation: Optional[int] = None,
    ) -> dict[str, Any]:
        """Place an embedded-board array (panel) referencing a child PCB.

        An embedded board is a grid of copies of a child .PcbDoc file,
        used for panelization (multi-up arrays, step-and-repeat).

        Args:
            child_path: Full path to the child .PcbDoc file.
            x, y: Bottom-left corner of the array in mils.
            rows, cols: Grid size (default 1x1).
            row_spacing_mils, col_spacing_mils: Pitch, cell to cell
                (board size plus the gap); 0 keeps Altium's default.
            mirror: Flip the child board over when True.
            layer: Placement layer for the embedded-board primitive.
            rotation: Turn the array 0, 90, 180 or 270 degrees.

        Returns:
            Dict with success, child_path, rows, cols, x, y, and the
            rotation read back when one was given. obj_query
            "eEmbeddedBoardObject" reads an array back.
        """
        params = {
            "child_path": child_path,
            "x": str(x),
            "y": str(y),
            "rows": str(rows),
            "cols": str(cols),
            "row_spacing_mils": str(row_spacing_mils),
            "col_spacing_mils": str(col_spacing_mils),
            "mirror": "true" if mirror else "false",
            "layer": layer,
        }
        if rotation is not None:
            if rotation not in (0, 90, 180, 270):
                return {"success": False, "error":
                        f"rotation must be 0, 90, 180 or 270, not {rotation!r}"}
            params["rotation"] = str(int(rotation))
        bridge = get_bridge()
        return await bridge.send_command_async("pcb.place_embedded_board", params)


def _dimension_values(*, angle=None, label=None, shape=None, sector=None, size=None,
                      radius=None, text_height=None, line_width=None, unit="",
                      precision=None, prefix=None, suffix=None) -> dict[str, str]:
    """The style and kind values of pcb_create_dimension / pcb_edit_dimension."""
    out: dict[str, str] = {}
    if angle is not None:
        out["angle"] = f"{float(angle):g}"
    if label is not None:
        out["label"] = str(label)
    if shape is not None:
        out["shape"] = dimensions.shape_code(shape)
    if sector is not None:
        if int(sector) not in (1, 2, 3, 4):
            raise ValueError("sector is 1, 2, 3 or 4")
        out["sector"] = str(int(sector))
    for key, value in (("size", size), ("radius", radius), ("text_height", text_height),
                       ("line_width", line_width)):
        if value is not None:
            if float(value) <= 0:
                raise ValueError(f"{key} must be above 0")
            out[key] = format_length(value)
    if unit:
        out["unit"] = dimensions.unit_code(unit)
    if precision is not None:
        if not 0 <= int(precision) <= 6:
            raise ValueError("precision is 0 to 6")
        out["precision"] = str(int(precision))
    if prefix is not None:
        out["prefix"] = str(prefix)
    if suffix is not None:
        out["suffix"] = str(suffix)
    return out
