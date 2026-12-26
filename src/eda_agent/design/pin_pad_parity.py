# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Symbol pin numbers against footprint pad names, before they are linked.

A symbol numbered 1 to 8 linked to a footprint whose pads are A1 to B4, or
one pin short of its exposed pad, compiles cleanly and is only found on the
board: the pad has no net, or the pin goes nowhere.
"""
from __future__ import annotations

from typing import Any, Iterable


def _plated(pad: dict[str, Any]) -> bool:
    return str(pad.get("plated", "true")).strip().lower() not in ("false", "0", "no")


def _surface_mount(pad: dict[str, Any]) -> bool:
    return str(pad.get("smd", "false")).strip().lower() in ("true", "1", "yes")


def _carries_net(pad: dict[str, Any]) -> bool:
    """Plated, or surface mount. Altium stores Plated = False on many SMD
    pads, so only an unplated pad that is not surface mount is a mounting
    hole (issue #484). A read without ``smd`` goes by plated alone."""
    return _plated(pad) or _surface_mount(pad)


def mapped_pads(pin_map: Any) -> dict[str, list[str]]:
    """``{pin: [pad, ...]}`` from a pin map's values, one pad or a list."""
    out: dict[str, list[str]] = {}
    for pin, pads in (pin_map or {}).items():
        listed = pads if isinstance(pads, (list, tuple)) else str(pads).split(",")
        named = [str(p).strip() for p in listed if str(p).strip()]
        if str(pin).strip() and named:
            out[str(pin).strip()] = named
    return out


def pin_pad_parity(pins: Iterable[dict[str, Any]],
                   pads: Iterable[dict[str, Any]],
                   pin_map: Any = None) -> dict[str, Any]:
    """``{ok, pins, pads, pins_without_pad, pads_without_pin, ignored_pads}``.

    Every pin number needs a pad of that name, and every named plated or
    surface-mount pad a pin. Pads with no name, and unplated holes, carry
    no net and are left out (``ignored_pads``). Several pads of one name (an exposed pad drawn
    in parts) and one number on several parts of a symbol are allowed.
    Alternate display modes of a pin are the same pin and count once.
    ``pin_map`` puts a pin on pads of other names: each of them must exist.
    """
    numbers: list[str] = []
    for pin in pins:
        if int(pin.get("display_mode", 0) or 0) != 0:
            continue
        numbers.append(str(pin.get("designator", "")).strip())
    named: list[str] = []
    ignored = 0
    for pad in pads:
        name = str(pad.get("name", "")).strip()
        if not name or not _carries_net(pad):
            ignored += 1
            continue
        named.append(name)
    pad_set = {n.upper() for n in named}
    pin_set = {n.upper() for n in numbers if n}
    unnumbered = sum(1 for n in numbers if not n)
    on = {pin.upper(): [p.upper() for p in listed]
          for pin, listed in mapped_pads(pin_map).items()}
    taken = {pad for n in pin_set for pad in on.get(n, [n])}
    no_pad = sorted({n for n in numbers if n and any(
        pad not in pad_set for pad in on.get(n.upper(), [n.upper()]))}, key=_order)
    no_pin = sorted({n for n in named if n.upper() not in taken}, key=_order)
    out: dict[str, Any] = {
        "ok": not no_pad and not no_pin and not unnumbered,
        "pins": len(pin_set), "pads": len(pad_set),
        "pins_without_pad": no_pad, "pads_without_pin": no_pin,
        "ignored_pads": ignored}
    if unnumbered:
        out["pins_without_number"] = unnumbered
    unknown = sorted((p for p in mapped_pads(pin_map) if p.upper() not in pin_set), key=_order)
    if unknown:
        out["ok"] = False
        out["mapped_pins_not_on_symbol"] = unknown
    return out


def _order(name: str) -> tuple[Any, ...]:
    """1, 2, 10 in number order; A1, A2, B1 by letters then number."""
    head = name.rstrip("0123456789")
    tail = name[len(head):]
    return (head, int(tail) if tail else -1, name)


def parity_reason(found: dict[str, Any], footprint: str) -> str:
    """The refusal, naming what differs."""
    parts = []
    if found.get("pins_without_pad"):
        parts.append("pins with no pad: " + ", ".join(found["pins_without_pad"][:20]))
    if found.get("pads_without_pin"):
        parts.append("pads with no pin: " + ", ".join(found["pads_without_pin"][:20]))
    if found.get("pins_without_number"):
        parts.append(f"{found['pins_without_number']} pin(s) without a number")
    if found.get("mapped_pins_not_on_symbol"):
        parts.append("pin_map names pins the symbol has not: "
                     + ", ".join(found["mapped_pins_not_on_symbol"][:20]))
    return (f"the symbol's pins and {footprint}'s pads do not match ({'; '.join(parts)}). "
            "Renumber the pins, rename the pads or give a pin_map so each "
            "pin has its pad, then link again")
