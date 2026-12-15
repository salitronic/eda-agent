# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Compare two boards, or two schematic sheets, object by object.

Pure functions over what the bridge reads: rows of ``rows.read_rows`` for a
board, the ``generic.get_sch_geometry`` reply for a sheet. Objects with a
name (a part by designator, a component pad by designator and pad name, a
schematic part by designator) are paired by that name and their fields
compared; the rest are compared as a multiset of their geometry, rounded to
the tolerance, so a moved track reads as one removed and one added.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable, Optional

#: Board kinds read for a comparison, with the fields that make each one.
BOARD_KINDS: dict[str, tuple[str, ...]] = {
    "part": ("designator", "pattern", "comment", "layer", "x", "y", "rotation"),
    "pad": ("designator", "name", "layer", "x", "y", "rotation", "x_size",
            "y_size", "shape", "hole", "net"),
    "via": ("x", "y", "hole", "size", "low_layer", "high_layer", "net"),
    "track": ("owner", "layer", "x1", "y1", "x2", "y2", "width", "net"),
    "arc": ("owner", "layer", "cx", "cy", "radius", "start_angle", "end_angle",
            "width", "net"),
    "text": ("owner", "role", "layer", "text", "x", "y", "rotation", "height"),
    "region": ("owner", "layer", "left", "bottom", "right", "top", "net"),
}

#: How many examples of each change a reply carries.
EXAMPLES = 20


def _round(value: Any, tol: float) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    if tol <= 0:
        return round(float(value), 6)
    return round(round(float(value) / tol) * tol, 6)


def _sig(row: dict[str, Any], fields: Iterable[str], tol: float) -> tuple:
    return tuple(_round(row.get(f), tol) for f in fields)


def _close(a: Any, b: Any, tol: float) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) \
            and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) <= max(tol, 1e-6)
    return a == b


def _multiset(rows_a: list[dict], rows_b: list[dict], fields: tuple[str, ...],
              tol: float) -> dict[str, Any]:
    ca = Counter(_sig(r, fields, tol) for r in rows_a)
    cb = Counter(_sig(r, fields, tol) for r in rows_b)
    only_a = list((ca - cb).elements())
    only_b = list((cb - ca).elements())
    return {
        "count_a": len(rows_a), "count_b": len(rows_b),
        "only_in_a": len(only_a), "only_in_b": len(only_b),
        "examples_only_in_a": [dict(zip(fields, s)) for s in only_a[:EXAMPLES]],
        "examples_only_in_b": [dict(zip(fields, s)) for s in only_b[:EXAMPLES]],
    }


def _named(rows_a: list[dict], rows_b: list[dict], key, fields: tuple[str, ...],
           tol: float) -> dict[str, Any]:
    """Pair rows by ``key(row)`` and list what changed on each pair. A name
    that repeats (the parts of one multi-part component) is paired in
    order, the second one as ``name#2``."""
    by_a, by_b = _keyed(rows_a, key), _keyed(rows_b, key)
    only_a = sorted(k for k in by_a if k not in by_b)
    only_b = sorted(k for k in by_b if k not in by_a)
    changed = []
    for k in sorted(k for k in by_a if k in by_b):
        diffs = {f: [by_a[k].get(f), by_b[k].get(f)] for f in fields
                 if not _close(by_a[k].get(f), by_b[k].get(f), tol)}
        if diffs:
            changed.append({"name": k, "changed": diffs})
    return {
        "count_a": len(rows_a), "count_b": len(rows_b),
        "only_in_a": len(only_a), "only_in_b": len(only_b), "changed": len(changed),
        "names_only_in_a": only_a[:EXAMPLES], "names_only_in_b": only_b[:EXAMPLES],
        "examples_changed": changed[:EXAMPLES],
    }


def _keyed(rows: list[dict], key) -> dict[str, dict]:
    out: dict[str, dict] = {}
    seen: Counter = Counter()
    for r in rows:
        k = key(r)
        seen[k] += 1
        out[k if seen[k] == 1 else f"{k}#{seen[k]}"] = r
    return out


def _total(kinds: dict[str, dict[str, Any]]) -> int:
    return sum(k.get("only_in_a", 0) + k.get("only_in_b", 0) + k.get("changed", 0)
               for k in kinds.values())


def compare_boards(a: dict[str, list[dict]], b: dict[str, list[dict]],
                   tolerance: float = 0.0,
                   footprint_primitives: bool = False) -> dict[str, Any]:
    """Compare two boards read kind by kind (``{kind: [row, ...]}``).

    A part's own tracks, arcs, texts and regions move with it, and the
    part is compared by designator already, so they are left out unless
    ``footprint_primitives``; its pads are always compared.
    """
    kinds: dict[str, dict[str, Any]] = {}
    for kind, fields in BOARD_KINDS.items():
        ra, rb = a.get(kind) or [], b.get(kind) or []
        if not footprint_primitives and kind in ("track", "arc", "text", "region"):
            ra = [r for r in ra if r.get("owner") != "component"]
            rb = [r for r in rb if r.get("owner") != "component"]
        if kind == "part":
            kinds[kind] = _named(ra, rb, lambda r: str(r.get("designator") or ""),
                                 fields[1:], tolerance)
        elif kind == "pad":
            own_a = [r for r in ra if r.get("designator")]
            own_b = [r for r in rb if r.get("designator")]
            named = _named(own_a, own_b,
                           lambda r: f"{r.get('designator')}.{r.get('name')}",
                           fields[2:], tolerance)
            free = _multiset([r for r in ra if not r.get("designator")],
                             [r for r in rb if not r.get("designator")],
                             fields[1:], tolerance)
            named["free_pads"] = free
            named["only_in_a"] += free["only_in_a"]
            named["only_in_b"] += free["only_in_b"]
            kinds[kind] = named
        else:
            kinds[kind] = _multiset(ra, rb, fields, tolerance)
    total = _total(kinds)
    return {"identical": total == 0, "differences": total, "kinds": kinds,
            "tolerance": tolerance, "footprint_primitives": footprint_primitives}


def _sheet_rows(geometry: dict[str, Any]) -> dict[str, list[dict]]:
    """The comparable objects of one ``get_sch_geometry`` reply."""
    out: dict[str, list[dict]] = {}
    out["component"] = [
        {"des": c.get("des"), "lib_ref": c.get("lib_ref"), "x": c.get("x"),
         "y": c.get("y"), "rot": c.get("rot"),
         "params": tuple(sorted((str(p.get("name")), str(p.get("text")))
                                for p in c.get("params") or [] if isinstance(p, dict)))}
        for c in geometry.get("components") or [] if isinstance(c, dict)]
    out["wire"] = [{"verts": tuple(tuple(_pt(v)) for v in w.get("verts") or [])}
                   for w in geometry.get("wires") or [] if isinstance(w, dict)]
    out["net_label"] = [{"text": n.get("text"), "x": n.get("x"), "y": n.get("y")}
                        for n in geometry.get("net_labels") or [] if isinstance(n, dict)]
    out["port"] = [{"name": p.get("name"), "x": p.get("x"), "y": p.get("y"),
                    "iotype": p.get("iotype")}
                   for p in geometry.get("ports") or [] if isinstance(p, dict)]
    out["power_port"] = [{"text": p.get("text"), "x": p.get("x"), "y": p.get("y")}
                         for p in geometry.get("power_ports") or [] if isinstance(p, dict)]
    out["junction"] = [{"x": j.get("x"), "y": j.get("y")}
                       for j in geometry.get("junctions") or [] if isinstance(j, dict)]
    out["sheet_symbol"] = [{"name": s.get("name"), "filename": s.get("filename"),
                            "x": s.get("x"), "y": s.get("y")}
                           for s in geometry.get("sheet_symbols") or [] if isinstance(s, dict)]
    return out


def _pt(v: Any) -> tuple:
    if isinstance(v, dict):
        return (v.get("x"), v.get("y"))
    if isinstance(v, (list, tuple)):
        return tuple(v[:2])
    return (v,)


def compare_sheets(a: dict[str, Any], b: dict[str, Any],
                   tolerance: float = 0.0) -> dict[str, Any]:
    """Compare two schematic sheets from their ``get_sch_geometry`` replies."""
    ra, rb = _sheet_rows(a), _sheet_rows(b)
    kinds: dict[str, dict[str, Any]] = {}
    for kind in ra:
        if kind == "component":
            kinds[kind] = _named(ra[kind], rb[kind], lambda r: str(r.get("des") or ""),
                                 ("lib_ref", "x", "y", "rot", "params"), tolerance)
        else:
            fields = tuple(ra[kind][0]) if ra[kind] else tuple(rb[kind][0]) if rb[kind] else ()
            kinds[kind] = _multiset(ra[kind], rb[kind], fields, tolerance)
    total = _total(kinds)
    return {"identical": total == 0, "differences": total, "kinds": kinds,
            "tolerance": tolerance}


def tally_added(before: Optional[dict[str, int]], after: Optional[dict[str, int]]
                ) -> dict[str, int]:
    """``{"kind@layer": n}`` gained between two tallies (only the gains)."""
    before, after = before or {}, after or {}
    return {k: int(after[k]) - int(before.get(k, 0)) for k in sorted(after)
            if int(after[k]) > int(before.get(k, 0))}
