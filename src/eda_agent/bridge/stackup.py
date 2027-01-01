# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The board's layer stack-up as ``pcb.get_layer_stackup`` gives it, with
each copper layer's dielectric filled from the physical stack where that
reply has none.

On Altium 26 the layer stack reply read a dielectric of 0 mil and constant
0 under every layer of a board whose Layer Stack Manager has FR-4 12.6 mil
at 4.8, so every reader of it (the stack-up CSV for the fab, the
comparison with a fab profile, the 3D render, the KiCad conversion,
impedance) worked from nothing. Everything reads the stack through here.
"""

from __future__ import annotations

from typing import Any, Optional


async def layer_stackup(bridge, timeout: Optional[float] = None) -> Any:
    """``pcb.get_layer_stackup``, its dielectrics filled (see the module)."""
    kw = {} if timeout is None else {"timeout": timeout}
    result = await bridge.send_command_async("pcb.get_layer_stackup", {}, **kw)
    return await fill_dielectrics(bridge, result)


async def fill_dielectrics(bridge, result: Any) -> Any:
    """Each copper layer's dielectric (all the plies beneath it, down to the
    next copper) from ``pcb.physical_stack``, when no layer of ``result`` has
    one; marked with ``dielectrics_from``. The reply as it was when that fails or the copper
    layers do not match."""
    layers = (result or {}).get("layers") if isinstance(result, dict) else None
    if not layers or any(float(l.get("dielectric_height_mils") or 0) > 0 for l in layers):
        return result
    try:
        phys = await bridge.send_command_async("pcb.physical_stack", {})
    except Exception:  # noqa: BLE001 - the reply stands as read
        return result
    stack = [l for l in (phys or {}).get("layers") or []
             if l.get("kind") in ("copper", "dielectric")]
    copper = [i for i, l in enumerate(stack) if l["kind"] == "copper"]
    if len(copper) != len(layers):
        return result
    # Under the last copper there is no gap: a coverlay or a stiffener, of
    # which the first is given, as read before.
    for layer, i, end in zip(sorted(layers, key=lambda l: l.get("order", 0)),
                             copper, copper[1:] + [copper[-1] + 2]):
        layer.update(_as_one(stack[i + 1:end]))
    result["dielectrics_from"] = "pcb_physical_stack"
    return result


def _as_one(plies: list[dict]) -> dict[str, Any]:
    """The plies of one copper gap as the one dielectric a layer entry holds:
    their total height, their constant weighted by thickness (0, unknown,
    when a ply has none), the thickest ply's material and kind, and how many
    there were, of what, when more than one."""
    plies = [p for p in plies if p.get("kind") == "dielectric"]
    if not plies:
        return {}
    main = max(plies, key=lambda p: float(p.get("thickness_mils") or 0))
    out = {"dielectric_type": main.get("material") or "dielectric",
           "dielectric_height_mils": main.get("thickness_mils", 0),
           "dielectric_constant": main.get("constant", 0)}
    kind = {1: "core", 2: "prepreg"}.get(main.get("dielectric_type"))
    if kind:
        out["dielectric_kind"] = kind
    if len(plies) == 1:
        return out
    heights = [float(p.get("thickness_mils") or 0) for p in plies]
    constants = [float(p.get("constant") or 0) for p in plies]
    total = sum(heights)
    known = total > 0 and all(c > 0 for c in constants)
    materials = dict.fromkeys(p["material"] for p in plies if p.get("material"))
    out["dielectric_materials"] = list(materials)
    out["dielectric_height_mils"] = round(total, 4)
    out["dielectric_constant"] = round(
        sum(h * c for h, c in zip(heights, constants)) / total, 4) if known else 0
    out["dielectric_plies"] = len(plies)
    return out


__all__ = ["layer_stackup", "fill_dielectrics"]
