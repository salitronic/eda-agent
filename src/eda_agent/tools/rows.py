# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""Rows: read the objects of one kind narrowly, write them back by id.

``rows_read`` lets Altium narrow the walk (one object kind, a scope such as
a footprint pattern or a net, a layer, a ``where``) and returns only the
fields asked for, as compact arrays. The caller decides what to change and
``rows_write`` sends one row per object, keyed by the id the read gave and
guarded by any of its fields: every row is checked first, and one row that
no longer matches refuses the whole call. One call each way, however many
objects. The contract is docs/ROWS_CONTRACT.md.

NUMBERS TRAVEL AS SCALED INTEGERS. The bridge side never parses or formats
a decimal: a length (field type ``l``) is Altium's own coordinate, 1/10000
mil; an angle (``a``) is 1/10000 degree; an integer (``i``) is as it is.
Every unit conversion happens here, from the field types the bridge lists
(rows.list_kinds): the caller works in mm or mil (``units``), or in the raw
integers with ``units="coord"``.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from ..bridge import get_bridge
from ..units import MM_PER_MIL
from ..via_structures import via_structure_number
from .rows_rules import check_rows

#: The docs a rows call can name.
DOCS = ("pcblib", "pcb", "schlib", "sch", "project")

#: Between the fields of a row and between the conditions of a where. Not
#: ';' or '|': both occur in real values (pin functions, Altium's own rule
#: strings), and rows take no escapes. A backtick appears in neither.
SEP = "`"

#: The units a caller may work in. "coord" = the wire's own integers.
UNITS = ("mm", "mil", "coord")

#: Coordinates per mil and per degree on the wire.
PER_MIL = 10000
PER_DEGREE = 10000

#: The 32-bit range the bridge keeps every integer in.
INT_MAX = 2147483647

#: A where condition: field, operator, value. Longest operators first.
_COND = re.compile(r"^\s*([A-Za-z_][\w]*)\s*(!=|<=|>=|!~|=|<|>|~)(.*)$", re.S)


def unit_for(doc: str, units: str) -> str | None:
    """The unit a call works in: the one named, else mil for the schematic
    docs and a project's parts (they sit on a 100 mil grid) and mm for the
    board ones.
    None for a unit that is not mm, mil or coord."""
    u = str(units or "").strip().lower()
    if u == "mils":
        u = "mil"
    if not u:
        return "mil" if doc in ("schlib", "sch", "project") else "mm"
    return u if u in UNITS else None


def _number(key: str, value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{key}: takes a number, not {value!r}")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key}: takes a number, not {value!r}") from None


def _checked(key: str, n: int) -> str:
    if abs(n) > INT_MAX:
        raise ValueError(f"{key}: {n} is outside what Altium can hold")
    return str(n)


def _points(key: str, value: Any) -> list[tuple[Any, Any]]:
    """A point list as given: [[x, y], ...] or the text "x,y;x,y"."""
    if isinstance(value, str):
        pts = []
        for part in value.split(";"):
            if not part.strip():
                continue
            xy = part.split(",")
            if len(xy) != 2:
                raise ValueError(f"{key}: a point is x,y, not {part.strip()!r}")
            pts.append((xy[0].strip(), xy[1].strip()))
        return pts
    try:
        return [(p[0], p[1]) for p in value if len(p) == 2]
    except TypeError:
        raise ValueError(f"{key}: takes points [[x, y], ...], not {value!r}") from None


def _outline(key: str, value: Any) -> list[tuple[Any, Any, Any]]:
    """An outline as given: [[x, y], [x, y, sweep], ...] or the text
    "x,y;x,y,sweep". A vertex with no sweep leaves by a straight edge."""
    if isinstance(value, str):
        parts = [p.split(",") for p in value.split(";") if p.strip()]
    else:
        try:
            parts = [list(p) for p in value]
        except TypeError:
            raise ValueError(f"{key}: takes vertices [[x, y, sweep], ...], "
                             f"not {value!r}") from None
    out = []
    for p in parts:
        if len(p) not in (2, 3):
            raise ValueError(f"{key}: a vertex is x, y or x, y, sweep, not {p!r}")
        out.append((p[0], p[1], p[2] if len(p) == 3 else 0))
    return out


def to_wire(key: str, ftype: str, value: Any, unit: str) -> str:
    """A value of a field of type ftype, given in unit, as the wire carries
    it. Raises ValueError for a value the field cannot take. A point list
    (type v) is every x and y a length, joined as x,y;x,y. An outline (type
    o) is x,y per vertex, with the sweep of the edge that leaves it (degrees,
    positive counter-clockwise) when that edge is an arc."""
    if ftype == "o":
        pts = _outline(key, value)
        if len(pts) < 3:
            raise ValueError(f"{key}: takes three or more vertices, not {value!r}")
        cells = []
        for x, y, sweep in pts:
            cell = f"{to_wire(key, 'l', x, unit)},{to_wire(key, 'l', y, unit)}"
            turn = to_wire(key, "a", sweep, unit)
            if abs(int(turn)) >= 360 * PER_DEGREE:
                raise ValueError(f"{key}: a sweep is under a full turn, not {sweep!r}")
            cells.append(cell if turn == "0" else f"{cell},{turn}")
        return ";".join(cells)
    if ftype == "v":
        pts = _points(key, value)
        if len(pts) < 2:
            raise ValueError(f"{key}: takes two or more points, not {value!r}")
        return ";".join(f"{to_wire(key, 'l', x, unit)},{to_wire(key, 'l', y, unit)}"
                        for x, y in pts)
    if ftype in ("l", "a", "i"):
        v = _number(key, value)
        if ftype == "i" or unit == "coord":
            if not v.is_integer():
                raise ValueError(f"{key}: takes a whole number, not {value!r}")
            return _checked(key, int(v))
        if ftype == "a":
            return _checked(key, round(v * PER_DEGREE))
        if unit == "mil":
            return _checked(key, round(v * PER_MIL))
        return _checked(key, round(v / MM_PER_MIL * PER_MIL))
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip()
    if SEP in text or "~~" in text:
        raise ValueError(f"{key}: a value may not hold a backtick or '~~'")
    return text


def _mm(n: int) -> float:
    """A coordinate in mm, the SHORTEST decimal that comes back to n: 59055
    reads 0.15, yet any coordinate read and written back is unchanged."""
    exact = n * MM_PER_MIL / PER_MIL
    for places in range(0, 8):
        x = round(exact, places)
        if round(x / MM_PER_MIL * PER_MIL) == n:
            return x
    return exact


def from_wire(ftype: str, value: Any, unit: str) -> Any:
    """A value the bridge replied with, in the caller's unit. A point list
    (type v) comes back as [[x, y], ...]."""
    if ftype == "v" and isinstance(value, str) and value:
        try:
            return [[from_wire("l", int(x), unit), from_wire("l", int(y), unit)]
                    for x, y in (p.split(",") for p in value.split(";"))]
        except ValueError:
            return value
    if ftype == "o" and isinstance(value, str) and value:
        try:
            out = []
            for p in value.split(";"):
                c = p.split(",")
                sweep = int(c[2]) if len(c) > 2 else 0
                out.append([from_wire("l", int(c[0]), unit), from_wire("l", int(c[1]), unit),
                            from_wire("a", sweep, unit)])
            return out
        except (ValueError, IndexError):
            return value
    if ftype not in ("l", "a") or unit == "coord" or value is None:
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    n = int(value)
    if ftype == "a":
        return round(n / PER_DEGREE, 4)
    if unit == "mil":
        return round(n / PER_MIL, 4)
    return _mm(n)


def _type_of(types: dict[str, str], key: str) -> str:
    return types.get(str(key).strip().lstrip("?").lower(), "")


def wire_rows(rows: list[dict[str, Any]], types: dict[str, str] | None = None,
              unit: str = "coord") -> list[dict[str, str]]:
    """Rows with every value as the wire carries it (numbers of a length or
    angle field scaled from unit, see the module head); a None value drops
    its field. A key starting with ``?`` is a guard (compared, not written).
    """
    types = types or {}
    out = []
    for i, row in enumerate(rows):
        if not str(row.get("id") or "").strip():
            raise ValueError(f"row {i}: id is required")
        w: dict[str, str] = {}
        for key, value in row.items():
            if value is None:
                continue
            name = str(key).strip()
            if not name or "=" in name or SEP in name:
                raise ValueError(f"row {i}: bad field name {key!r}")
            ftype = "s" if name == "id" else _type_of(types, name)
            try:
                if name.lstrip("?").lower() == "structure_type":
                    # A via's IPC-4761 type may be given by name ("type3a").
                    value = via_structure_number(value)
                w[name] = to_wire(name, ftype, value, unit)
            except ValueError as exc:
                raise ValueError(f"row {i}: {exc}") from None
        out.append(w)
    return out


def position_last(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Text rows with x and y after every other field, whatever the caller's
    order: a turn, a new size or another text moves the anchor x and y set."""
    return [{**{k: v for k, v in row.items() if k not in ("x", "y")},
             **{k: row[k] for k in ("x", "y") if k in row}} for row in rows]


def join_rows(wired: list[dict[str, str]]) -> str:
    """Wire rows as the text the bridge reads: ``id=..`?guard=..`field=..``
    joined by ``~~``."""
    return "~~".join(SEP.join(f"{k}={v}" for k, v in w.items()) for w in wired)


def encode_rows(rows: list[dict[str, Any]], types: dict[str, str] | None = None,
                unit: str = "coord") -> str:
    """Rows as the wire format (wire_rows, then join_rows)."""
    return join_rows(wire_rows(rows, types, unit))


def encode_where(where: str | list[str], types: dict[str, str] | None = None,
                 unit: str = "coord") -> str:
    """A where as the wire carries it: conditions joined by the backtick, a
    number of a length / angle / integer field scaled from unit. A string
    is taken as conditions already joined by the backtick."""
    conds = where.split(SEP) if isinstance(where, str) else list(where)
    out = []
    for cond in conds:
        text = str(cond).strip()
        if not text:
            continue
        m = _COND.match(text)
        ftype = _type_of(types or {}, m[1]) if m else ""
        if m and ftype in ("l", "a", "i") and m[2] not in ("~", "!~"):
            text = f"{m[1]}{m[2]}{to_wire(m[1], ftype, m[3].strip(), unit)}"
        out.append(text)
    return SEP.join(out)


def _scope_wire(scope: dict[str, str] | None, unit: str) -> dict[str, str]:
    """Scope keys, one parameter each; a board's bounds are lengths."""
    out = {}
    for key, value in (scope or {}).items():
        if str(key) == "bounds":
            parts = value if isinstance(value, (list, tuple)) else str(value).split(",")
            value = ",".join(to_wire("bounds", "l", p, unit) for p in parts)
        out[str(key)] = str(value)
    return out


#: Characters the table file uses itself (section line, type marker, the
#: swapped line breaks); a value may not hold them.
_TABLE_RESERVED = ("\x01", "\x02", "\x10", "\x11")


def table_text(wired: list[dict[str, str]]) -> str:
    """Wire rows as the FLAT TABLE the bridge loads without parsing
    (table_file; RowsTableTake in RowsCore.pas): lines joined by CRLF,
    sections divided by a line holding chr(1) -- a header (ROWSTABLE 1,
    rows, cells, whether values had line breaks), the distinct keys, the
    ids, each row's first cell and its end, then every key and every value,
    row after row, each row's id first. Keys in lower case, values trimmed,
    as the bridge's own parse leaves them. Raises ValueError for a row the
    table cannot carry (a key twice, a reserved character)."""
    keys: list[str] = []
    vals: list[str] = []
    ids: list[str] = []
    starts: list[str] = []
    ends: list[str] = []
    distinct: dict[str, None] = {}
    breaks = False
    for i, w in enumerate(wired):
        row: dict[str, str] = {}
        for k, v in w.items():
            key = str(k).strip().lower()
            if key in row:
                raise ValueError(f"row {i}: field {key!r} given twice")
            row[key] = str(v).strip()
        rid = row.pop("id", "")
        if not rid:
            raise ValueError(f"row {i}: id is required")
        starts.append(str(len(keys)))
        for key, value in [("id", rid), *row.items()]:
            if not key or any(c in key for c in ("\r", "\n", *_TABLE_RESERVED)):
                raise ValueError(f"row {i}: bad field name {key!r}")
            if any(c in value for c in _TABLE_RESERVED):
                raise ValueError(f"row {i}: {key} holds a control character the rows "
                                 "table reserves")
            if "\r" in value or "\n" in value:
                if key == "id":
                    raise ValueError(f"row {i}: an id may not hold a line break")
                breaks = True
                value = value.replace("\r", "\x10").replace("\n", "\x11")
            keys.append(key)
            vals.append(value)
            distinct[key] = None
        ends.append(str(len(keys)))
        ids.append(rid)
    head = ["ROWSTABLE 1", str(len(ids)), str(len(keys)), "1" if breaks else "0"]
    sections = [head, list(distinct), ids, starts, ends, keys, vals]
    return "\r\n\x01\r\n".join("\r\n".join(sec) for sec in sections) + "\r\n"


def _table_file(bridge, wired: list[dict[str, str]]):
    """Write the rows as a table file in the bridge workspace (table_text)
    and return its path, or None when the bridge has no workspace (then the
    rows go inline and the bridge parses them)."""
    folder = getattr(getattr(bridge, "config", None), "workspace_dir", None)
    if folder is None:
        return None
    path = folder / f"rows_{uuid.uuid4().hex}.tbl"
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        f.write(table_text(wired))
    return path


def _profiled(reply: Any, t0: float, t1: float) -> Any:
    """A reply whose data carries the bridge's ``profile`` gets the client's
    side too: ``client`` = ms before sending, ``round_trip`` = ms from
    sending to the reply, ``outside`` = the round trip less Altium's total
    (the request and reply files, main's polling and JSON handling)."""
    data = reply.get("data", reply) if isinstance(reply, dict) else None
    prof = data.get("profile") if isinstance(data, dict) else None
    if isinstance(prof, dict):
        prof["client"] = round((t1 - t0) * 1000)
        prof["round_trip"] = round((time.perf_counter() - t1) * 1000)
        if isinstance(prof.get("total"), (int, float)):
            prof["outside"] = prof["round_trip"] - prof["total"]
    return reply


def rows_as_dicts(reply: dict[str, Any]) -> list[dict[str, Any]]:
    """A rows_read reply's arrays as one dict per object."""
    data = reply.get("data", reply)
    fields = data.get("fields") or []
    return [dict(zip(fields, values)) for values in data.get("rows") or []]


#: The rows.list_kinds entry per bridge, per (doc, kind).
_KINDS: dict[int, dict[tuple[str, str], dict[str, Any]]] = {}


async def kind_entry(bridge, doc: str, kind: str) -> dict[str, Any]:
    """The rows.list_kinds entry of (doc, kind) -- fields with type and
    writable, the container guard -- asked of the bridge once."""
    known = _KINDS.get(id(bridge))
    if known is None:
        reply = await bridge.send_command_async("rows.list_kinds", {})
        data = reply.get("data", reply) if isinstance(reply, dict) else {}
        entries = data.get("kinds") if isinstance(data, dict) else None
        known = {(e.get("doc"), e.get("kind")): e for e in entries or []
                 if isinstance(e, dict)}
        if known:
            _KINDS[id(bridge)] = known
    return known.get((doc, kind), {})


def types_of(entry: dict[str, Any]) -> dict[str, str]:
    """A kind entry's field types by name."""
    return {f.get("name"): f.get("type") for f in entry.get("fields") or []}


async def field_types(bridge, doc: str, kind: str) -> dict[str, str]:
    """The field types of (doc, kind), asked of the bridge once."""
    return types_of(await kind_entry(bridge, doc, kind))


def decode_reply(reply: dict[str, Any], types: dict[str, str], unit: str) -> dict[str, Any]:
    """A read or write reply with its lengths and angles in unit. The bridge
    client hands back the reply's data itself; a ``{"data": ...}`` wrapper
    is read too."""
    if not isinstance(reply, dict) or unit == "coord":
        return reply
    data = reply.get("data", reply)
    if not isinstance(data, dict):
        return reply
    fields = data.get("fields")
    if isinstance(fields, list) and isinstance(data.get("rows"), list):
        kinds = [_type_of(types, f) for f in fields]
        data["rows"] = [[from_wire(t, v, unit) for t, v in zip(kinds, row)]
                        for row in data["rows"]]
    if isinstance(data.get("results"), list):
        data["results"] = [
            {k: from_wire(_type_of(types, k), v, unit) for k, v in r.items()}
            if isinstance(r, dict) else r for r in data["results"]]
    if "units" in data:
        data["units"] = unit
    return reply


#: The pcblib kinds rows_create makes, and the fields only a create may set
#: (RowsCreateSpec in Rows.pas).
#: The drawing kinds of a sheet (doc sch) and of a symbol (doc schlib).
DRAW_KINDS = ("line", "polyline", "arc", "polygon", "rectangle", "text", "frame",
              "round_rectangle", "ellipse", "elliptical_arc")
CREATE_KINDS = ("pad", "via", "track", "pin") + DRAW_KINDS
#: The copper-side kinds made in a footprint and on a board.
PCBLIB_CREATE = ("pad", "via", "track", "arc", "text", "region")
PCB_CREATE = ("track", "arc", "text", "region")
#: (doc, kind) pairs rows_create makes.
CREATE_PAIRS = (tuple(("pcblib", k) for k in PCBLIB_CREATE)
                + tuple(("pcb", k) for k in PCB_CREATE) + (("schlib", "pin"),)
                + tuple((d, k) for d in ("schlib", "sch") for k in DRAW_KINDS))
#: (doc, kind) pairs rows_delete removes.
DELETE_KINDS = ((("schlib", "pin"),)
                + tuple((d, k) for d in ("schlib", "sch") for k in DRAW_KINDS)
                + tuple((d, k) for d in ("pcblib", "pcb")
                        for k in ("track", "arc", "text", "region"))
                + (("pcblib", "fill"),))


def create_fields(doc: str, kind: str) -> tuple[str, ...]:
    """The fields only a create may set (the bridge's create tables)."""
    if doc == "pcblib":
        return {"pad": ("layer",), "via": ("x", "y")}.get(kind, ())
    if doc == "pcb":
        return ("net",)
    if doc == "schlib":
        return ("part", "mode")
    return ()


def create_doc(kind: str, doc: str, footprint: str, symbol: str) -> str:
    """The document a create goes to: the one named, else by what the call
    gives (a footprint: pcblib; a symbol: schlib), else the kind's home."""
    if str(doc).strip():
        return str(doc).strip().lower()
    if str(footprint).strip():
        return "pcblib"
    if str(symbol).strip() or kind == "pin":
        return "schlib"
    return "sch" if kind in DRAW_KINDS else "pcblib"


def created_results(reply: Any) -> Any:
    """A rows.create_rows reply with ``results`` filled in when the bridge
    answered the short form (``ids``: one id per row in the order sent, '-'
    for a row not created): {"row": place from 1, "id", "ok"} per row."""
    data = reply.get("data", reply) if isinstance(reply, dict) else None
    if isinstance(data, dict) and data.get("ids") and not data.get("results"):
        made = [str(v) if str(v) not in ("", "-") else "" for v in data["ids"]]
        data["results"] = [{"row": str(i + 1), "id": v, "ok": bool(v)}
                           for i, v in enumerate(made)]
    return reply


def create_entry(entry: dict[str, Any], kind: str, doc: str = "") -> dict[str, Any]:
    """A kind's rows.list_kinds entry as a create sees it: the fields only a
    create may set marked writable. {} for no entry."""
    if not entry:
        return {}
    extra = create_fields(doc or str(entry.get("doc", "")), kind)
    fields = [dict(f, writable=True) if f.get("name") in extra else f
              for f in entry.get("fields") or []]
    return dict(entry, fields=fields)


def register_rows_tools(mcp) -> None:
    """Register the rows tools."""

    @mcp.tool()
    async def rows_list_kinds() -> dict[str, Any]:
        """The object kinds rows_read / rows_write handle, with their fields.

        Returns:
            ``kinds``: one entry per (doc, kind) with ``container_guard``
            (the ``?`` guard every written row must carry) and ``fields``
            (name; type s text / b boolean / l length / a angle / i
            integer; writable).
        """
        return await get_bridge().send_command_async("rows.list_kinds", {})

    @mcp.tool()
    async def rows_read(
        doc: str,
        kind: str,
        scope: dict[str, str] | None = None,
        layer: str = "",
        where: str | list[str] = "",
        fields: str = "",
        offset: int = 0,
        limit: int = 5000,
        units: str = "",
        library_path: str = "",
        profile: bool = False,
        document_path: str = "",
    ) -> dict[str, Any]:
        """Read the objects of ONE kind, narrowed inside Altium.

        For many objects at once: one call, only what is asked for. Ids in
        the reply name the objects for rows_write until they change.

        Args:
            doc: "pcblib", "pcb" (the focused board), "schlib", "sch"
                (one schematic sheet, its own drawing only) or "project"
                (kind "part": every placed part, id = sheet@x,y).
            kind: One object kind, e.g. "track"; rows_list_kinds lists them.
            scope: Where to look, per doc. pcblib: {"footprint": "BGA*"};
                pcb: net, layer, designator, pattern, owner (free /
                component / all), bounds, poured (tracks / arcs); schlib:
                {"symbol": "LM*"} (default: the symbol on screen);
                project: {"sheet": "Power*", "compile": "false"}.
            layer: One layer by its user or Altium name.
            where: Conditions, all must hold: a list such as
                ["width=0.15", "length>1"], or one string joined by a
                backtick. Each is field op value, op = != < > <= >= ~
                (wildcard) !~.
            fields: Comma list of fields to return; default all. id is
                always first.
            offset: Skip this many matches (paging).
            limit: At most this many rows (0 = no limit); "more" says
                when there are more.
            units: "mm", "mil" (default mil for schlib, mm otherwise) or
                "coord" (the raw integers: 1/10000 mil, 1/10000 degree).
            library_path: For a library doc; default the focused one.
            profile: Add ``profile``: ms per stage inside Altium, the
                total, and the round trip seen from here.
            document_path: sch: an open sheet, default the one in front;
                project: an open .PrjPcb, default the focused one.

        Returns:
            ``fields``, ``rows`` (arrays in field order), ``count``,
            ``offset``, ``more``, ``scanned``, ``note``.
        """
        unit = unit_for(doc, units)
        if unit is None:
            return {"success": False, "error": f"units must be one of {UNITS}, not {units!r}"}
        if doc not in DOCS:
            return {"success": False, "error": f"doc must be one of {DOCS}"}
        bridge = get_bridge()
        types = await field_types(bridge, doc, kind)
        try:
            params: dict[str, Any] = {"doc": doc, "kind": kind}
            params.update(_scope_wire(scope, unit))
            params.update({"layer": layer, "where": encode_where(where, types, unit),
                           "fields": fields, "offset": str(int(offset)),
                           "limit": str(int(limit)), "library_path": library_path})
            if document_path:
                params["document_path"] = document_path
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if profile:
            params["profile"] = "1"
        t0 = time.perf_counter()
        reply = await bridge.send_command_async("rows.read_rows", params)
        return decode_reply(_profiled(reply, t0, t0), types, unit)

    @mcp.tool()
    async def rows_write(
        doc: str,
        kind: str,
        rows: list[dict[str, Any]],
        scope: dict[str, str] | None = None,
        units: str = "",
        library_path: str = "",
        profile: bool = False,
        undo: bool = True,
        document_path: str = "",
        verify: bool = True,
    ) -> dict[str, Any]:
        """Write a different value to each object, by the ids rows_read gave.

        All or nothing: every row is checked first, then every object is
        found by id and every guard compared; one miss writes nothing.
        Never adds or removes an object.

        Args:
            doc: As in rows_read.
            kind: As in rows_read.
            rows: One dict per object: "id" (required), guards as
                "?field": value (compared, not written; pcblib rows need
                "?footprint", schlib "?symbol"), then the fields to write.
                E.g. {"id": "123", "?footprint": "SOT23", "?width": 0.15,
                "width": 0.12}.
            scope: pcb only: the read's scope (net, layer ...), so the
                write finds its objects without walking the whole board.
            units: As in rows_read.
            library_path: For a library doc; default the focused one.
            profile: As in rows_read; ``client`` = ms spent here before
                sending (checks, the table file).
            undo: pcblib and pcb only. False skips Altium's undo record
                for each object: about a third of the write time on many
                objects, but the write gets no undo step and one undo
                afterwards also takes back the edit before it. Keep a
                copy of the document first.
            verify: pcblib and pcb only. False skips the read-back of
                every written field and answers counts only (no
                ``results``): read the rows afterwards. Library pads
                and vias then also skip the look before the write, so
                a row already right is written again.
            document_path: sch only: an open sheet; default the one in
                front. A project row names its sheet in its id.

        Returns:
            ``rows``, ``written``, ``failed`` (a write that did not read
            back), ``repeats``, ``results`` (each written field read back,
            with ``ok``), ``note``.
        """
        unit = unit_for(doc, units)
        if unit is None:
            return {"success": False, "error": f"units must be one of {UNITS}, not {units!r}"}
        if doc not in DOCS:
            return {"success": False, "error": f"doc must be one of {DOCS}"}
        if not rows:
            return {"success": False, "error": "rows is empty"}
        if any(not str(r.get("id") or "").strip() for r in rows):
            return {"success": False, "error": "every row needs an id"}
        for name, on in (("undo", undo), ("verify", verify)):
            if not on and doc not in ("pcblib", "pcb"):
                return {"success": False, "error": f"BAD_PARAM: {name}=false is for "
                        f"pcblib and pcb writes only, not {doc}/{kind}"}
        bridge = get_bridge()
        entry = await kind_entry(bridge, doc, kind)
        t0 = time.perf_counter()
        if not entry:
            return {"success": False, "error": f"BAD_KIND: no rows kind {doc}/{kind}"}
        types = types_of(entry)
        try:
            wired = wire_rows(position_last(rows) if kind == "text" else rows,
                              types, unit)
            params: dict[str, Any] = {"doc": doc, "kind": kind}
            params.update(_scope_wire(scope, unit))
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        # Every check that needs nothing from Altium, here: the bridge keeps
        # only a backstop and the checks against the document.
        code, problem = check_rows(doc, kind, wired, entry)
        if code:
            return {"success": False, "error": f"{code}: {problem}"}
        if not undo:
            params["undo"] = "false"
        if not verify:
            params["verify"] = "false"
        params["library_path"] = library_path
        if document_path:
            params["document_path"] = document_path
        if profile:
            params["profile"] = "1"
        try:
            path = _table_file(bridge, wired)
        except ValueError as exc:
            return {"success": False, "error": f"BAD_ROWS: {exc}; nothing was changed"}
        if path is None:
            params["rows"] = join_rows(wired)
            t1 = time.perf_counter()
            reply = await bridge.send_command_async("rows.write_rows", params)
            return decode_reply(_profiled(reply, t0, t1), types, unit)
        params["table_file"] = path.name
        t1 = time.perf_counter()
        try:
            reply = await bridge.send_command_async("rows.write_rows", params)
        finally:
            path.unlink(missing_ok=True)
        return decode_reply(_profiled(reply, t0, t1), types, unit)

    @mcp.tool()
    async def rows_create(
        kind: str,
        footprint: str = "",
        rows: list[dict[str, Any]] | None = None,
        like: str = "",
        units: str = "",
        library_path: str = "",
        profile: bool = False,
        symbol: str = "",
        part: int = 1,
        mode: int = 0,
        functions_from_description: bool = False,
        document_path: str = "",
        doc: str = "",
    ) -> dict[str, Any]:
        """Create many pads, vias or tracks in one PcbLib footprint, many
        pins in one SchLib symbol, or many drawing objects (line, polyline,
        arc, polygon, rectangle, text, frame = a text frame, round_rectangle,
        ellipse, elliptical_arc) on a sheet or in a symbol.

        One object per row. With ``like`` each is a copy of that object
        with the row's fields written over it, so a pad cluster is one
        full pad and then rows of x, y, name: 1000 copied pads take about
        a second. No undo step per object and no read-back: read the
        rows afterwards when the result matters.

        Args:
            doc: pcblib, pcb, schlib or sch. Left out: pcblib when
                ``footprint`` is given, schlib when ``symbol`` is, else
                the sheet for a drawing kind. pcb (the board in front)
                makes FREE tracks, arcs and texts: each row needs layer,
                and may carry net.
            kind: pad, via, track, arc, text or region (PcbLib footprint;
                track, arc, text, region on a board; a region row needs
                layer and outline = [[x, y], [x, y, sweep], ...], sweep
                the degrees of a true arc to the next vertex, positive
                counter-clockwise), pin (SchLib symbol),
                line, polyline, arc, polygon, rectangle, text or frame (a
                drawing: in ``symbol`` when given, else on the sheet).
            footprint: The footprint that gets them; it is made current.
            symbol: The symbol that gets pins or drawings (exact name).
            document_path: A drawing on a sheet: the open sheet, default
                the one in front.
            part: In a symbol: the part of a row that names none (0 =
                every part). A row may carry part and mode of its own.
            mode: In a symbol: the display mode likewise (0 = normal).
            functions_from_description: pin only: a pin whose row has a
                description like "A/B/C" and no functions gets those as
                its function list.
            rows: One dict of fields per new object, as rows_write takes
                them (no id, no guard). A via takes x and y here, a pad
                its layer.
            like: The id (from rows_read) of an object of this kind in
                this footprint to copy. Empty: new default objects; a
                pad or track row then needs layer.
            units: As in rows_read.
            library_path: Default the focused library.
            profile: As in rows_read.

        Returns:
            ``created``, ``failed``, ``results`` (``row`` = the row's
            place from 1, ``id`` = the new object), ``note``.
        """
        doc = create_doc(kind, doc, footprint, symbol)
        if (doc, kind) not in CREATE_PAIRS:
            return {"success": False, "error": "BAD_KIND: rows_create is not built for "
                    f"{doc}/{kind}; it makes pcblib {', '.join(PCBLIB_CREATE)}, pcb "
                    f"{', '.join(PCB_CREATE)}, schlib pin, and for sch and schlib "
                    f"{', '.join(DRAW_KINDS)}"}
        if str(like).strip() and (doc, kind) not in (
                ("pcblib", "pad"), ("pcblib", "via"), ("pcblib", "track"), ("schlib", "pin")):
            return {"success": False, "error": "like is for footprint pads, vias, tracks and "
                    "symbol pins; here a row carries every field itself"}
        unit = unit_for(doc, units)
        if unit is None:
            return {"success": False, "error": f"units must be one of {UNITS}, not {units!r}"}
        guard, holder = ("?symbol", symbol) if doc == "schlib" else ("?footprint", footprint)
        if doc in ("sch", "pcb"):
            guard, holder = "", ""
        elif not str(holder).strip():
            return {"success": False, "error": f"{guard[1:]} is required"}
        if not rows:
            return {"success": False, "error": "rows is empty"}
        if any("id" in {str(k).strip().lower() for k in r} for r in rows):
            return {"success": False, "error": "a created row has no id: the reply gives it"}
        bridge = get_bridge()
        entry = create_entry(await kind_entry(bridge, doc, kind), kind, doc)
        t0 = time.perf_counter()
        if not entry:
            return {"success": False, "error": f"BAD_KIND: no rows kind {doc}/{kind}"}
        types = types_of(entry)
        labelled = [dict(r, id=str(i + 1), **({guard: holder} if guard else {}))
                    for i, r in enumerate(rows)]
        try:
            wired = wire_rows(position_last(labelled) if kind == "text" else labelled,
                              types, unit)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        code, problem = check_rows(doc, kind, wired, entry)
        if code:
            return {"success": False, "error": f"{code}: {problem}"}
        params: dict[str, Any] = {"doc": doc, "kind": kind, "like": str(like).strip(),
                                  "library_path": library_path}
        if doc == "schlib":
            if part < 0 or mode < 0:
                return {"success": False, "error": "part and mode are 0 or more"}
            params["part"] = str(int(part))
            params["mode"] = str(int(mode))
            if functions_from_description:
                params["functions_from"] = "description"
        if doc == "sch":
            params["document_path"] = document_path
        if profile:
            params["profile"] = "1"
        try:
            path = _table_file(bridge, wired)
        except ValueError as exc:
            return {"success": False, "error": f"BAD_ROWS: {exc}; nothing was created"}
        if path is None:
            params["rows"] = join_rows(wired)
            t1 = time.perf_counter()
            reply = await bridge.send_command_async("rows.create_rows", params)
            return created_results(_profiled(reply, t0, t1))
        params["table_file"] = path.name
        t1 = time.perf_counter()
        try:
            reply = await bridge.send_command_async("rows.create_rows", params)
        finally:
            path.unlink(missing_ok=True)
        return created_results(_profiled(reply, t0, t1))

    @mcp.tool()
    async def rows_delete(
        doc: str,
        kind: str,
        symbol: str = "",
        part: int | None = None,
        mode: int | None = None,
        where: str | list[str] = "",
        library_path: str = "",
        profile: bool = False,
        document_path: str = "",
        everything: bool = False,
        footprint: str = "",
        layer: str = "",
        scope: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Remove many objects of one kind from one container in one call.

        For a generator that erases what is there and sends a new set
        (rows_create): the pins or the drawing of a SchLib symbol, a
        table or artwork on a sheet (found again by its colour).

        Args:
            doc: schlib (one symbol), sch (one sheet), pcblib (one
                footprint) or pcb (the board in front: FREE objects
                only, never a part's or a pour's).
            kind: pin (schlib); the drawing kinds of sch and schlib;
                track, arc, text, region for pcblib and pcb; fill for
                pcblib.
            footprint: pcblib: the footprint whose objects go.
            layer: pcblib: only the objects on this layer.
            scope: pcb: net, layer and bounds as rows_read takes them.
                pcblib: bounds only, from the footprint origin: the
                objects whose box overlaps or touches it.
            symbol: schlib: the symbol whose objects go (exact name).
            part: schlib: only the objects of this part (0 = shared by
                every part). Left out: every part.
            mode: schlib: only this display mode. Left out: every one.
            where: Conditions as rows_read takes them; all must hold,
                e.g. ["color=8388736"]. Left out in a symbol: every
                object of the kind the scope holds.
            everything: sch and pcb: with no ``where`` (and on a board
                no scope), remove every object of the kind. Without it
                such a call is refused.
            library_path: Default the focused library.
            document_path: sch: the open sheet, default the one in front.
            profile: As in rows_read.

        Returns:
            ``matched``, ``removed``, ``left`` (still there after the
            removal: 0 when all went), ``route``.
        """
        if (doc, kind) not in DELETE_KINDS:
            built = ", ".join(f"{d}/{k}" for d, k in DELETE_KINDS)
            return {"success": False, "error": f"BAD_KIND: rows_delete is built for {built}, "
                    f"not {doc}/{kind}"}
        if doc == "schlib" and not str(symbol).strip():
            return {"success": False, "error": "symbol is required"}
        if doc == "pcblib" and not str(footprint).strip():
            return {"success": False, "error": "footprint is required"}
        if doc == "pcblib" and scope and set(scope) != {"bounds"}:
            return {"success": False, "error": "in a footprint scope takes bounds only "
                    "(layer and footprint are their own arguments)"}
        if doc == "sch" and not where and not everything:
            return {"success": False, "error": "on a sheet give where, or everything=True "
                    "to remove every object of the kind"}
        if doc == "pcb" and not where and not scope and not everything:
            return {"success": False, "error": "on a board give where, a scope, or "
                    "everything=True to remove every free object of the kind"}
        bridge = get_bridge()
        entry = await kind_entry(bridge, doc, kind)
        if not entry:
            return {"success": False, "error": f"BAD_KIND: no rows kind {doc}/{kind}"}
        params: dict[str, Any] = {"doc": doc, "kind": kind}
        if doc == "schlib":
            params["symbol"] = str(symbol).strip()
            params["library_path"] = library_path
        elif doc == "pcblib":
            params["footprint"] = str(footprint).strip()
            params["library_path"] = library_path
            if str(layer).strip():
                params["layer"] = str(layer).strip()
            try:
                params.update(_scope_wire(scope, unit_for(doc, "") or ""))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            part = mode = None
        else:
            if doc == "sch":
                params["document_path"] = document_path
            else:
                params.update(_scope_wire(scope, unit_for(doc, "") or ""))
            if everything and not where:
                params["all"] = "true"
            part = mode = None
        try:
            if where:
                params["where"] = encode_where(where, types_of(entry), unit_for(doc, "") or "")
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        for name, value in (("part", part), ("mode", mode)):
            if value is not None:
                if value < 0:
                    return {"success": False, "error": f"{name} is 0 or more"}
                params[name] = str(int(value))
        if profile:
            params["profile"] = "1"
        t0 = time.perf_counter()
        reply = await bridge.send_command_async("rows.delete_rows", params)
        return _profiled(reply, t0, t0)
