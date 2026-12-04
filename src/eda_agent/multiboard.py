# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The connections of a multi-board design, and the checks run on them.

Altium's multi-board schematic joins the connectors of several boards. Its
compiled model gives each connector (designator, part number, unique id) and
each net between connector pins; each board project gives the nets those
pins carry on the board itself. This joins the two and checks the result.

A connector's unique id is ``<document>\\<module>\\<component>``: the middle
part tells apart two modules built from the same board (two memory modules,
say), whose connectors share a designator.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Iterable, Optional

from .core.net_naming import is_ground_net, is_power_net

#: Board-side net names that mean the pin is on no net of its own.
_NO_NET = ("", "?")


def module_of(unique_id: str) -> str:
    """The module part of a connector's unique id ('' when it has none)."""
    parts = str(unique_id or "").split("\\")
    return parts[-2] if len(parts) >= 3 else ""


def is_unnamed(net: str) -> bool:
    """A net Altium named after one pin (NetJ13_3), or no net at all."""
    n = (net or "").strip()
    return n in _NO_NET or (n.startswith("Net") and "_" in n
                            and not n[3:4].islower())


def kind_of(net: str) -> str:
    """'ground', 'power' or 'signal' by the usual rail names, or a voltage in
    the name (IO_2V5); '' for none."""
    if (net or "").strip() in _NO_NET:
        return ""
    if is_ground_net(net):
        return "ground"
    if is_power_net(net) or voltage_of(net) is not None:
        return "power"
    return "signal"


def modules(components: list[dict]) -> dict[str, list[dict]]:
    """The connectors of each module, keyed by module id, in reading order."""
    out: dict[str, list[dict]] = defaultdict(list)
    for c in components:
        out[module_of(c.get("unique_id", ""))].append(c)
    return dict(out)


def match_boards(modules_: dict[str, list[dict]],
                 board_parts: dict[str, dict[str, dict]]) -> dict[str, dict]:
    """Which board project each module is built from.

    ``board_parts`` maps a board project to {designator: {"comment", "nets"}}
    for the connector designators asked of it. A board matches a module when
    every connector of the module is on it with the same part number; a
    designator alone is not enough (X1 is a connector on one board and a
    crystal on another). Returns {module: {"board", "candidates"}}; board is
    '' when none or several match.
    """
    out: dict[str, dict] = {}
    for mod, comps in modules_.items():
        hits = []
        for board, parts in board_parts.items():
            if all((parts.get(c["designator"]) or {}).get("comment", "").strip().lower()
                   == str(c.get("comment", "")).strip().lower() for c in comps):
                hits.append(board)
        out[mod] = {"board": hits[0] if len(hits) == 1 else "",
                    "candidates": hits}
    return out


def connections(raw: dict, boards: dict[str, dict],
                board_parts: dict[str, dict[str, dict]]) -> list[dict]:
    """Each net of the multi-board schematic, its ends with their board nets.

    An end is {designator, module, board, pin, pin_name, board_net}; board
    and board_net are '' where the board is not known.
    """
    out = []
    for net in raw.get("nets") or []:
        ends = []
        for pin in net.get("pins") or []:
            desig, number, name, uid = (list(pin) + ["", "", "", ""])[:4]
            mod = module_of(uid)
            board = (boards.get(mod) or {}).get("board", "")
            nets = ((board_parts.get(board) or {}).get(desig) or {}).get("nets") or {}
            ends.append({"designator": desig, "module": mod, "board": board,
                         "pin": number, "pin_name": name,
                         "board_net": nets.get(number, "") if board else ""})
        out.append({"net": net.get("name", ""), "ends": ends})
    return out


def voltage_of(net: str) -> Optional[float]:
    """The voltage a rail's name states (3V3, +5V, 1.8V, VCC_12V), or None."""
    m = re.search(r"(?<![0-9.])(\d+)(?:[vV](\d+)|(?:\.(\d+))?[vV])(?![0-9])", net or "")
    if not m:
        return None
    whole, after_v, after_dot = m.group(1), m.group(2), m.group(3)
    frac = after_v or after_dot or ""
    return float(f"{whole}.{frac}" if frac else whole)


def _pins(ends: list[dict]) -> list[str]:
    return sorted({f"{e['designator']}.{e['pin']}" for e in ends})


def audit(raw: dict, boards: dict[str, dict], conns: list[dict],
          limit: int = 50) -> dict[str, Any]:
    """Checks a mated system for the faults a schematic of one board hides.

    Each finding is one pair of board nets with the pins where they meet.

    Errors:
    - power_to_ground: a rail on one board meets ground on the other.
    - voltage_mismatch: two rails whose names state different voltages meet.
    - signals_joined: one net of a board reaches pins that carry two or more
      different signal nets of another board, so those are shorted there.
    - unmated: a connector of the multi-board schematic with no connection.
    - board_unknown: a module whose board project could not be told.
    Notes:
    - one_side_unused: a pin on a net meets a pin on no net.
    - rails_named_differently: two rails meet under different names and no
      voltage in the names says they differ (VDD_DDR and VDD).
    - rails_joined: one rail of a board feeds several rails of another (a
      2.5 V net feeding both VPP and VDDSPD).
    Names of signals that differ across a mating (DQ05 against DDR4_DQ5)
    are normal and not reported. Each list is cut at ``limit``.
    """
    pairs: dict[tuple, dict] = {}

    def add(check: str, a: dict, b: dict) -> None:
        key = (check,) + tuple(sorted(((a["module"], a["board_net"]), (b["module"], b["board_net"]))))
        entry = pairs.setdefault(key, {"check": check, "a": a["board_net"] or "no net",
                                       "b": b["board_net"] or "no net",
                                       "a_board": a["board"], "b_board": b["board"],
                                       "ends": []})
        entry["ends"] += [a, b]

    for c in conns:
        ends = [e for e in c["ends"] if e["board"]]
        for i, a in enumerate(ends):
            for b in ends[i + 1:]:
                ka, kb = kind_of(a["board_net"]), kind_of(b["board_net"])
                if {ka, kb} == {"power", "ground"}:
                    add("power_to_ground", a, b)
                elif ka == kb == "power":
                    va, vb = voltage_of(a["board_net"]), voltage_of(b["board_net"])
                    if va is not None and vb is not None and abs(va - vb) > 1e-6:
                        add("voltage_mismatch", a, b)
                    elif a["board_net"].strip().upper() != b["board_net"].strip().upper():
                        add("rails_named_differently", a, b)
                if bool(ka) != bool(kb):
                    used, unused = (a, b) if ka else (b, a)
                    add("one_side_unused", used, unused)

    found: dict[str, list] = defaultdict(list)
    for entry in pairs.values():
        pins = _pins(entry.pop("ends"))
        entry["pin_count"] = len(pins)
        entry["pins"] = pins[:20]
        found[entry.pop("check")].append(entry)

    # A board net that meets, through the mating, more than one net of one
    # other module: those nets are joined through this board.
    reach: dict[tuple, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for c in conns:
        ends = [e for e in c["ends"] if e["board"] and not is_unnamed(e["board_net"])]
        for a in ends:
            for b in ends:
                if a["module"] != b["module"]:
                    reach[(a["module"], a["board_net"])][b["module"]].add(b["board_net"])
    for (mod, net), others in sorted(reach.items()):
        for other, nets in sorted(others.items()):
            if len(nets) < 2:
                continue
            kinds = {kind_of(n) for n in nets} | {kind_of(net)}
            if "signal" in kinds:
                check = "signals_joined"
            elif kinds == {"power"}:
                check = "rails_joined"
            else:
                # Grounds alone are one return; a rail among them is the
                # power_to_ground already reported pin by pin.
                continue
            found[check].append({"net": net, "module": mod, "joins": sorted(nets),
                                 "in_module": other})

    mated = {e["designator"] + "\\" + e["module"] for c in conns for e in c["ends"]}
    for comp in raw.get("components") or []:
        key = comp.get("designator", "") + "\\" + module_of(comp.get("unique_id", ""))
        if key not in mated:
            found["unmated"].append({"designator": comp.get("designator", ""),
                                     "module": module_of(comp.get("unique_id", "")),
                                     "comment": comp.get("comment", "")})
    for mod, b in sorted(boards.items()):
        if not b.get("board"):
            found["board_unknown"].append({"module": mod,
                                           "candidates": b.get("candidates", [])})

    errors = ("power_to_ground", "voltage_mismatch", "signals_joined", "unmated",
              "board_unknown")
    notes = ("one_side_unused", "rails_named_differently", "rails_joined")
    cap = max(limit, 0)
    return {"errors": {k: len(found.get(k, [])) for k in errors},
            "notes": {k: len(found.get(k, [])) for k in notes},
            "findings": {k: v[:cap] for k, v in found.items()},
            "truncated": any(len(v) > cap for v in found.values())}


def designators_of(raw: dict) -> list[str]:
    """The distinct connector designators of the multi-board schematic."""
    seen: list[str] = []
    for c in raw.get("components") or []:
        d = c.get("designator", "")
        if d and d not in seen:
            seen.append(d)
    return seen


def board_parts_from(replies: Iterable[tuple[str, Optional[dict]]]) -> dict[str, dict[str, dict]]:
    """{board: {designator: {"comment", "nets": {pin: net}}}} from each board
    project's connectivity reply."""
    out: dict[str, dict[str, dict]] = {}
    for board, reply in replies:
        parts: dict[str, dict] = {}
        for c in (reply or {}).get("components") or []:
            parts[c.get("designator", "")] = {
                "comment": c.get("comment", ""),
                "nets": {str(p.get("pin_number", "")): p.get("net", "")
                         for p in c.get("pins") or []}}
        out[board] = parts
    return out
