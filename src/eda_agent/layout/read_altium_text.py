# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Tracks, arcs and pads from Altium's own text form of the live board.

Walking a board from a script costs time on every object before a single
property is read, and tracks and arcs are nearly all of a board's objects.
Altium writes the board it holds, unsaved edits included, as text in one
call (``pcb.save_board_text``, format ascii): one record a line, ``|KEY=value|KEY=value...``. Its lengths are mils to
four places, which is the internal unit exactly, and every record names
its net, part and pour by index.

The text has no regions and no dimensions, and it names every mechanical
layer above 16 as Mechanical16, so this gives the tracks and arcs off
Mechanical16 and up, as the very entries the script's copper read sends
for them; the rest of the board is read through the script. Anything it
cannot account for (a layer it does not know, a link to nothing) raises
``TextUnusable``, and the caller reads those tracks through the script.

Pads come the same way (``pads``), for a check that needs their copper and
not their solder mask, which the text does not give the way the script does.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

#: Altium's internal units in one mil.
_PER_MIL = 10000

_FIXED_LAYERS = {
    "TOP": "TopLayer", "BOTTOM": "BottomLayer",
    "TOPOVERLAY": "TopOverlay", "BOTTOMOVERLAY": "BottomOverlay",
    "TOPPASTE": "TopPaste", "BOTTOMPASTE": "BottomPaste",
    "TOPSOLDER": "TopSolder", "BOTTOMSOLDER": "BottomSolder",
    "KEEPOUT": "KeepOutLayer", "MULTILAYER": "MultiLayer",
    "DRILLGUIDE": "DrillGuide", "DRILLDRAWING": "DrillDrawing",
}
_NUMBERED_LAYERS = (("MID", "MidLayer"), ("PLANE", "InternalPlane"),
                    ("MECHANICAL", "Mechanical"))


class TextUnusable(ValueError):
    """The board text holds something this reader cannot turn into the
    script's entries exactly."""


def records(text: str) -> Iterable[dict[str, str]]:
    """Each ``|KEY=value|...`` line as a dict."""
    for line in text.splitlines():
        if line.startswith("|"):
            rec: dict[str, str] = {}
            for part in line[1:].split("|"):
                key, _, value = part.partition("=")
                rec[key] = value
            yield rec


def layer_name(token: str) -> str:
    """Altium's layer word in the text (TOP, MID2, MECHANICAL17) as the
    script names the layer (TopLayer, MidLayer2, Mechanical17)."""
    if token in _FIXED_LAYERS:
        return _FIXED_LAYERS[token]
    for prefix, name in _NUMBERED_LAYERS:
        if token.startswith(prefix) and token[len(prefix):].isdigit():
            return name + token[len(prefix):]
    raise TextUnusable(f"layer {token!r}")


def text_cannot_place(layer: str) -> bool:
    """A layer the text cannot name: Mechanical16 and up, all written
    Mechanical16."""
    return layer.startswith("Mechanical") and layer[10:].isdigit() and int(layer[10:]) >= 16


_LENGTH = re.compile(r"\s*(-?\d+(?:\.\d+)?)mil\s*")


def length(value: str) -> int:
    """A length as the text writes it ('61059.1696mil') in internal units.
    Refused unless it lands on a whole unit, so nothing is rounded."""
    m = _LENGTH.fullmatch(value)
    if not m:
        raise TextUnusable(f"length {value!r}")
    whole, _, frac = m.group(1).partition(".")
    if len(frac) > 4:
        raise TextUnusable(f"length {value!r} finer than the internal unit")
    sign = -1 if whole.startswith("-") else 1
    return sign * (abs(int(whole)) * _PER_MIL + int((frac + "0000")[:4]))


def _angle(value: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise TextUnusable(f"angle {value!r}") from None


def _number(value: float):
    """An angle as the script's JSON gives it: a whole number of degrees
    is an integer there."""
    return int(value) if value == int(value) else value


def _pour_name(value: str) -> str:
    """A pour's name, which the text writes as character codes ('71,78,68'
    is GND)."""
    if not value:
        return ""
    try:
        return "".join(chr(int(c)) for c in value.split(","))
    except ValueError:
        raise TextUnusable(f"pour name {value!r}") from None


def tracks_and_arcs(text: str, skip_layers: Iterable[str] = (),
                    mechanical: bool = True) -> list[dict]:
    """The board's tracks and arcs, as the script's copper read sends them,
    except those on ``skip_layers`` (script layer names) and, unless
    ``mechanical``, those on a layer it cannot place them on reliably
    (text_cannot_place)."""
    nets: dict[str, str] = {}
    pours: dict[str, tuple[str, str]] = {}
    designators: dict[str, str] = {}
    parts: set[str] = set()
    pending: list[dict] = []
    for rec in records(text):
        kind = rec.get("RECORD")
        if kind == "Net":
            nets[rec["ID"]] = rec.get("NAME", "")
        elif kind == "Component":
            parts.add(rec["ID"])
        elif kind == "Polygon":
            pours[rec["ID"]] = (_pour_name(rec.get("NAME", "")), rec.get("NET", ""))
        elif kind == "Text" and rec.get("DESIGNATOR") == "True" and "COMPONENT" in rec:
            designators[rec["COMPONENT"]] = rec.get("TEXT", "")
        elif kind in ("Track", "Arc"):
            pending.append(rec)
    # The text's encoding of a name outside ASCII is not pinned down: such a
    # board is read through the script.
    for name in [*nets.values(), *designators.values(), *(n for n, _ in pours.values())]:
        if not name.isascii():
            raise TextUnusable("a name outside ASCII")
    skip = set(skip_layers)
    out: list[dict] = []
    for rec in pending:
        layer = layer_name(rec.get("LAYER", ""))
        if layer in skip or (not mechanical and text_cannot_place(layer)):
            continue
        # A plane's own outline pieces: poured, of no pour by name.
        plane_piece = rec.get("POLYGON") == "-2"
        if plane_piece and not layer.startswith("InternalPlane"):
            raise TextUnusable(f"pour index -2 on {layer}")
        net = ""
        if "NET" in rec:
            if rec["NET"] not in nets:
                raise TextUnusable(f"net index {rec['NET']}")
            net = nets[rec["NET"]]
        comp = ""
        if "COMPONENT" in rec:
            if rec["COMPONENT"] not in parts:
                raise TextUnusable(f"part index {rec['COMPONENT']}")
            comp = designators.get(rec["COMPONENT"], "")
        pour = pour_net = ""
        poured = "POLYGON" in rec
        if poured and not plane_piece:
            if rec["POLYGON"] not in pours:
                raise TextUnusable(f"pour index {rec['POLYGON']}")
            pour, pour_net_id = pours[rec["POLYGON"]]
            pour_net = nets.get(pour_net_id, "")
        if rec["RECORD"] == "Track":
            v = [length(rec["X1"]), length(rec["Y1"]), length(rec["X2"]), length(rec["Y2"]),
                 length(rec["WIDTH"])]
            k = "track"
        else:
            v = [length(rec["LOCATION.X"]), length(rec["LOCATION.Y"]), length(rec["RADIUS"]),
                 _number(_angle(rec["STARTANGLE"])), _number(_angle(rec["ENDANGLE"])),
                 length(rec["WIDTH"])]
            k = "arc"
        out.append({"k": k, "v": v, "layer": layer, "net": net, "comp": comp,
                    "keepout": rec.get("KEEPOUT") == "TRUE", "in_polygon": poured,
                    "pour": pour, "pour_net": pour_net})
    return out


# ---------------------------------------------------------------------------
# Pads
# ---------------------------------------------------------------------------

_SHAPES = {"ROUND": "round", "RECTANGLE": "rect", "OCTAGONAL": "octagon",
           "ROUNDEDRECTANGLE": "roundrect"}
_HOLES = {"0": "round", "1": "square", "2": "slot"}
_SHAPE_KEY = re.compile(r"(?:TOP|MID\d*|BOT)SHAPE")
_OFFSET_KEY = re.compile(r"PAD[XY]OFFSET\d+")

#: Altium's V7 ids of the copper layers, as REMOVEDPADS lists them: the top
#: is this plus 1, mid layer n this plus n + 1, the bottom this plus 0xFFFF.
_COPPER_ID = 0x01000000
_REMOVED = re.compile(r"SerializeLayerHash\.Version=2,ClassName=CustomLayerHash,((?:\d+=[01],?)*)")


def _copper_keys(layer: str) -> tuple[int, str, tuple[str, ...]]:
    """Of a copper layer: its V7 id, how its shape and corner keys start,
    and how its size keys start, the most particular first."""
    if layer == "TopLayer":
        return _COPPER_ID + 1, "TOPLAYER", ("TOP",)
    if layer == "BottomLayer":
        return _COPPER_ID + 0xFFFF, "BOTTOMLAYER", ("BOT",)
    if layer.startswith("MidLayer") and layer[8:].isdigit() and 1 <= int(layer[8:]) <= 30:
        n = int(layer[8:])
        return _COPPER_ID + n + 1, f"MIDLAYER{n}", ("MID",) if n == 1 else (f"MID{n}", "MID")
    raise TextUnusable(f"pad copper on {layer}")


def _removed_layers(value: str) -> set[int]:
    """The layers Altium removed an unconnected pad from, by V7 id."""
    m = _REMOVED.fullmatch(value)
    if not m:
        raise TextUnusable(f"removed pads {value[:80]!r}")
    pairs = (part.split("=") for part in m.group(1).split(",") if part)
    removed = {int(layer) for layer, on in pairs if on == "1"}
    # An id of no copper layer means the ids are not numbered as above.
    for layer in removed:
        if not (_COPPER_ID < layer <= _COPPER_ID + 31 or layer == _COPPER_ID + 0xFFFF):
            raise TextUnusable(f"removed pad on layer id {layer}")
    return removed


def _pad_size(rec: dict[str, str], axis: str, keys: Iterable[str]) -> int:
    """A pad's size along one axis: XSIZE where every layer has the same,
    else the layer's own. Each axis is written its own way."""
    for key in (f"{axis}SIZE", *(k + axis + "SIZE" for k in keys)):
        if key in rec:
            return length(rec[key])
    raise TextUnusable(f"a pad without {axis}SIZE")


def _custom_size(rec: dict[str, str]) -> Optional[tuple[int, int]]:
    """The width and height of a custom-shaped pad, None for a pad of a
    plain shape. Its XSIZE and YSIZE are placeholders: the script reports
    the extent of the outline. Taken from an outline of straight edges
    centred on the pad only, the one kind compared with the script."""
    if not any(re.match(r"S\d+\.", k) for k in rec):
        return None
    if any(re.match(r"S[1-9]\d*\.", k) for k in rec) or rec["LAYER"] == "MULTILAYER":
        raise TextUnusable("a pad with several custom shapes")
    count = int(rec.get("S0.VERTEXCOUNT", 0))
    if count < 3 or any(rec.get(f"S0.KIND{i}") != "0" for i in range(count)):
        raise TextUnusable("a custom pad with arcs")
    size = []
    for axis in "XY":
        at = [length(rec[f"S0.V{axis}{i}"]) for i in range(count)]
        if min(at) != -max(at):
            raise TextUnusable("a custom pad off its own centre")
        size.append(max(at) - min(at))
    return size[0], size[1]


def _pad_entry(rec: dict[str, str], signal: list[str], net: str, comp: str) -> dict:
    layer = layer_name(rec["LAYER"])
    through = layer == "MultiLayer"
    if rec["PADMODE"] not in ("0", "1", "2"):
        raise TextUnusable(f"pad mode {rec['PADMODE']!r}")
    for key, value in rec.items():
        # Neither was on any board the text was compared with the script on.
        if _OFFSET_KEY.fullmatch(key) and length(value):
            raise TextUnusable("a pad set off from its hole")
        if _SHAPE_KEY.fullmatch(key):
            raise TextUnusable("a pad whose shape differs by layer")
    own = rec["OVERRIDEWITHV6_6SHAPES"] == "TRUE"
    custom = _custom_size(rec)
    removed = _removed_layers(rec["REMOVEDPADS"]) if "REMOVEDPADS" in rec else set()

    def on(name: str) -> list:
        layer_id, prefix, sizes = _copper_keys(name)
        word = rec[prefix + "SHAPE"] if own else rec["SHAPE"]
        if word not in _SHAPES:
            raise TextUnusable(f"pad shape {word!r}")
        corner = int(rec[prefix + "CRPCT"]) if own else 50
        w, h = custom or (_pad_size(rec, "X", sizes), _pad_size(rec, "Y", sizes))
        entry = [name, "custom" if custom else _SHAPES[word], w, h, corner, 0, 0]
        return entry + [layer_id in removed] if through else entry

    if rec["HOLETYPE"] not in _HOLES:
        raise TextUnusable(f"hole type {rec['HOLETYPE']!r}")
    if not rec["NAME"].isascii():
        raise TextUnusable("a name outside ASCII")
    return {"comp": comp, "name": rec["NAME"], "x": length(rec["X"]), "y": length(rec["Y"]),
            "rotation": _number(_angle(rec["ROTATION"])), "layer": layer, "net": net,
            "simple": rec["PADMODE"] == "0",
            "top": on("TopLayer")[1:4], "mid": on("MidLayer1")[1:4],
            "bot": on("BottomLayer")[1:4],
            "copper": [on(name) for name in (signal if through else [layer])],
            "hole": length(rec["HOLESIZE"]), "hole_type": _HOLES[rec["HOLETYPE"]],
            "hole_width": length(rec["HOLEWIDTH"]),
            "hole_rotation": _number(_angle(rec["HOLEROTATION"])),
            "plated": rec["PLATED"] == "TRUE"}


def pads(text: str, signal: Iterable[str]) -> tuple[str, list[dict]]:
    """The file of the board the text is of, and its pads as the script's
    pads read sends them, but for the solder mask (tent, from_hole, mask)
    and the mode's number. ``signal`` is the board's signal layers, top
    down: those a through pad has copper on."""
    signal = list(signal)
    if not signal:
        # A through pad would have copper nowhere and overlap nothing.
        raise TextUnusable("no signal layers given")
    file = ""
    nets: dict[str, str] = {}
    designators: dict[str, str] = {}
    parts: set[str] = set()
    found: list[dict[str, str]] = []
    for rec in records(text):
        kind = rec.get("RECORD")
        if kind == "Pad":
            found.append(rec)
        elif kind == "Board":
            file = file or rec.get("FILENAME", "")
        elif kind == "Net":
            nets[rec["ID"]] = rec.get("NAME", "")
        elif kind == "Component":
            parts.add(rec["ID"])
        elif kind == "Text" and rec.get("DESIGNATOR") == "True" and "COMPONENT" in rec:
            designators[rec["COMPONENT"]] = rec.get("TEXT", "")
    if not all(name.isascii() for name in (*nets.values(), *designators.values())):
        raise TextUnusable("a name outside ASCII")
    out = []
    for rec in found:
        if "NET" in rec and rec["NET"] not in nets:
            raise TextUnusable(f"net index {rec['NET']}")
        if "COMPONENT" in rec and rec["COMPONENT"] not in parts:
            raise TextUnusable(f"part index {rec['COMPONENT']}")
        try:
            out.append(_pad_entry(rec, signal, nets.get(rec.get("NET", ""), ""),
                                  designators.get(rec.get("COMPONENT", ""), "")))
        except (KeyError, ValueError) as exc:
            if isinstance(exc, TextUnusable):
                raise
            raise TextUnusable(f"pad record: {exc!r}") from exc
    return file, out
