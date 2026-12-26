# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Check that the board's pads carry the nets the schematic gives their pins.

Update PCB can report success and still leave pads with no net: one part
came back with 10 of its 13 pads unbound while its twin was complete, and
nothing in the reply said so. It showed up later as unrouted nets.

This compares the two sides offline. The schematic side is the
``components`` list from proj_get_connectivity_many (``pins`` with
``pin_number`` and ``net``); the board side is the ``pads`` list from
pcb_get_pad_properties (``component``, ``name`` and ``net``). Pins and
pads are matched on designator and pin number, ignoring case and
surrounding spaces, since pad names like "a1" and "A1" both occur. A
component's ``pin_map`` (its footprint model's, "(A:2),(K:1, 3)") says
which pads a pin is on instead: pin A on pad 2, pin K on pads 1 and 3.

A pin with no net is unconnected on the schematic and is only counted.
A pad with no component (a fiducial, a mounting hole) has no pin to
match and is left out. A pad name can repeat on one part, a thermal pad
split in several pieces for example, and each copy is checked.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable

DEFAULT_LIMIT = 200


def _key(designator: Any, pin: Any) -> tuple[str, str]:
    return (str(designator or "").strip().upper(),
            str(pin or "").strip().upper())


_MAPPED = re.compile(r"\(([^():]+):([^()]*)\)")


def parse_pin_map(text: Any) -> dict[str, list[str]]:
    """``{PIN: [PAD, ...]}`` in upper case from Altium's pin map text."""
    out: dict[str, list[str]] = {}
    for pin, pads in _MAPPED.findall(str(text or "")):
        named = [p.strip().upper() for p in pads.split(",") if p.strip()]
        if named:
            out.setdefault(pin.strip().upper(), []).extend(named)
    return out


def pads_of_pins(components: Iterable[Any]) -> dict[tuple[str, str], list[str]]:
    """``(designator, pin) -> pads`` for the pins a pin map names."""
    out: dict[tuple[str, str], list[str]] = {}
    for comp in components or []:
        if isinstance(comp, dict):
            for pin, pads in parse_pin_map(comp.get("pin_map")).items():
                out[_key(comp.get("designator"), pin)] = pads
    return out


def schematic_pin_nets(components: Iterable[Any]) -> dict[tuple[str, str], str]:
    """``(designator, pin) -> net`` from proj_get_connectivity_many."""
    nets: dict[tuple[str, str], str] = {}
    for comp in components or []:
        if not isinstance(comp, dict):
            continue
        for pin in comp.get("pins") or []:
            if not isinstance(pin, dict):
                continue
            key = _key(comp.get("designator"), pin.get("pin_number"))
            if all(key):
                nets[key] = str(pin.get("net") or "").strip()
    return nets


def board_pad_nets(pads: Iterable[Any]) -> dict[tuple[str, str], list[str]]:
    """``(designator, pad) -> [net of each pad of that name]``."""
    nets: dict[tuple[str, str], list[str]] = {}
    for pad in pads or []:
        if not isinstance(pad, dict):
            continue
        key = _key(pad.get("component"), pad.get("name"))
        if all(key):
            nets.setdefault(key, []).append(str(pad.get("net") or "").strip())
    return nets


def _listed(out: dict[str, Any], name: str, rows: list[dict], limit: int):
    out[name] = rows[:limit]
    out[f"{name}_count"] = len(rows)
    out[f"{name}_truncated"] = len(rows) > limit


def verify_eco(components: Iterable[Any], pads: Iterable[Any], *,
               limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Compare schematic pin nets with board pad nets.

    Returns ``complete`` (true only when both sides were read and every
    pin with a net has pads carrying that net) and four lists, each
    with a ``_count`` and a ``_truncated`` flag past ``limit``:

    - ``unbound``: the pin has a net and a pad of that name has none.
      This is what an unfinished ECO leaves.
    - ``mismatched``: the pad carries a different net.
    - ``pins_without_pad``: a pin with a net has no pad on the board.
    - ``pads_without_pin``: a part's pad has no pin on the schematic.

    A row names the ``pin``, and its ``pad`` too where a pin map puts the
    pin on a pad of another name.

    A pin alone on its net, where the board has no such net, is an unused
    pin: the compiled project names a net for it and the update makes none.
    It is counted in ``pins_alone_on_their_net`` and is not ``unbound``.

    ``unbound_by_component`` counts the unbound pads per part, which is
    how a pcb_bind_pad_nets repair is laid out. ``nothing_compared`` is
    true when either side came back empty, from the wrong project, an
    uncompiled one, or no board; that is never reported as complete.
    """
    components = list(components or [])
    pins = schematic_pin_nets(components)
    mapped = pads_of_pins(components)
    board = board_pad_nets(pads)

    unbound: list[dict] = []
    mismatched: list[dict] = []
    without_pad: list[dict] = []
    unconnected = 0
    alone = 0
    pins_on = Counter(net for net in pins.values() if net)
    board_nets = {net for nets in board.values() for net in nets if net}
    for (designator, pin), net in sorted(pins.items()):
        if not net:
            unconnected += 1
            continue
        pads_here = mapped.get((designator, pin), [pin])
        if (pins_on[net] == 1 and net not in board_nets
                and all((designator, pad) in board for pad in pads_here)
                and not any(n for pad in pads_here
                            for n in board[(designator, pad)])):
            alone += 1
            continue
        for pad in pads_here:
            row = {"designator": designator, "pin": pin}
            if pad != pin:
                row["pad"] = pad
            if (designator, pad) not in board:
                without_pad.append({**row, "net": net})
                continue
            for pad_net in board[(designator, pad)]:
                if not pad_net:
                    unbound.append({**row, "net": net})
                elif pad_net != net:
                    mismatched.append({**row, "schematic_net": net,
                                       "pad_net": pad_net})
    has_pin = {(d, pad) for d, pin in pins for pad in mapped.get((d, pin), [pin])}
    without_pin = [
        {"designator": designator, "pin": pin, "net": pad_net}
        for (designator, pin), pad_nets in sorted(board.items())
        if (designator, pin) not in has_pin
        for pad_net in pad_nets
    ]

    by_component: dict[str, int] = {}
    for row in unbound:
        by_component[row["designator"]] = by_component.get(
            row["designator"], 0) + 1

    nothing_compared = not pins or not board
    out: dict[str, Any] = {
        "complete": not (nothing_compared or unbound or mismatched
                         or without_pad),
        "nothing_compared": nothing_compared,
        "pins_checked": len(pins),
        "pads_checked": sum(len(v) for v in board.values()),
        "pins_unconnected": unconnected,
        "pins_alone_on_their_net": alone,
        "unbound_by_component": dict(sorted(by_component.items())),
    }
    _listed(out, "unbound", unbound, limit)
    _listed(out, "mismatched", mismatched, limit)
    _listed(out, "pins_without_pad", without_pad, limit)
    _listed(out, "pads_without_pin", without_pin, limit)
    return out
