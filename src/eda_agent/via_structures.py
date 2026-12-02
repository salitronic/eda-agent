# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe
"""IPC-4761 via structure types (#511): the "Via Features" type of a via.

The number is the position in Altium's own list, checked on AD 26.12
against vias set by hand in the Properties panel. A via never given a type,
and one set to None, has no structure object and reads 0. Altium builds a
typed via's features (tenting, covering, plugging, filling, capping) from
the number itself. The Pascal half is Utils.pas ViaStructureName /
ViaStructureCode, the same table.
"""

from __future__ import annotations

from typing import Any

#: (short name, Altium's words) by type number.
VIA_STRUCTURES: tuple[tuple[str, str], ...] = (
    ("none", "None"),
    ("type1a", "Tenting"),
    ("type1b", "Tenting"),
    ("type2a", "Tenting & Covering"),
    ("type2b", "Tenting & Covering"),
    ("type3a", "Plugging"),
    ("type3b", "Plugging"),
    ("type4a", "Plugging & Covering"),
    ("type4b", "Plugging & Covering"),
    ("type5", "Filling"),
    ("type6a", "Filling & Covering"),
    ("type6b", "Filling & Covering"),
    ("type7", "Filling & Capping"),
)

#: The names a caller may write, for messages.
NAMES = ", ".join(name for name, _ in VIA_STRUCTURES)


def via_structure_number(value: Any) -> int:
    """A type as a caller gives it, as its number: 0 .. 12, or a name with
    case, spaces, '-' and '_' ignored and the 'type' prefix optional
    ("Type3a", "type 3a", "3a", "none"). A bare number is always the
    NUMBER: 5 is Type3a, "type5" is 9. Raises ValueError otherwise."""
    if isinstance(value, bool):
        raise ValueError(f"structure_type: {value!r} is not a via type")
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        n = int(value)
        if 0 <= n < len(VIA_STRUCTURES):
            return n
        raise ValueError(f"structure_type: {value!r} is outside 0 to 12")
    text = str(value).strip().lower()
    for ch in " -_":
        text = text.replace(ch, "")
    if text.isdigit() and int(text) < len(VIA_STRUCTURES):
        return int(text)
    if text == "none":
        return 0
    if text.startswith("type"):
        text = text[4:]
    for n, (name, _) in enumerate(VIA_STRUCTURES):
        if n and name[4:] == text:
            return n
    raise ValueError(f"structure_type: {value!r} is not 0 to 12 or one of {NAMES}")
