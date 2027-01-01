# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Refusing an item of a list for a key its tool does not read.

An argument a tool does not take is refused; inside a list it was dropped,
and the reply said added or placed: a pad given x_mm landed at the origin
with the default size.
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Iterable

#: Words too far from the key they stand for to be matched by spelling.
_MEANT = {"rot": "rotation", "width": "x_size", "height": "y_size"}

_UNIT = re.compile(r"_(mils|mil|mm)$")


def unread_keys(items: Any, known: Iterable[str], name: str) -> str:
    """Why ``items`` (the list ``name``) is refused for a key nothing
    reads, or ``""``. The first item with one is named, with the key it
    probably meant."""
    known = frozenset(known)
    for i, item in enumerate(items or []):
        if not isinstance(item, dict):
            return f"{name}[{i}] is not an object. Nothing was done"
        unread = sorted(str(k) for k in item if k not in known)
        if not unread:
            continue
        said = []
        for key in unread:
            stem = _UNIT.sub("", key)
            if stem != key and stem in known:
                said.append(f"{key} ({stem} with a unit in its name: give {stem}, "
                            "in the call's unit)")
                continue
            near = ([_MEANT[key]] if _MEANT.get(key) in known else
                    difflib.get_close_matches(key, sorted(known), n=1, cutoff=0.6))
            said.append(f"{key} (did you mean {near[0]}?)" if near else key)
        who = str(item.get("designator") or "").strip()
        return (f"{name}[{i}]{f' ({who})' if who else ''} has a key this tool does "
                f"not read: {', '.join(said)}. It takes "
                f"{', '.join(sorted(known))}. Nothing was done")
    return ""
