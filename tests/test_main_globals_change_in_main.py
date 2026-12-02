# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Inc and Dec on a Main.pas global happen in Main.pas only.

Dec(SheetsSkipped) in AnnotationMatrix.pas stopped the whole script
project from compiling: Altium answered "Variable <SheetsSkipped> not
defined" and the bridge never started. A unit may read Main's globals
and assign them, but Inc / Dec take the variable itself, and the script
engine does not resolve another unit's global there. Main.pas offers a
routine for each change instead (SheetReadAnotherWay).
"""
from __future__ import annotations

import re
from pathlib import Path

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _main_globals() -> set[str]:
    text = (ALTIUM / "Main.pas").read_text(encoding="utf-8", errors="replace")
    head = text[:text.index("Function ")] if "Function " in text else text
    block = head[head.index("\nVar") if "\nVar" in head else 0:]
    block = re.sub(r"\{[^}]*\}", " ", block)
    return set(re.findall(r"(?m)^\s+([A-Za-z_]\w*)\s*:\s*[A-Za-z_]", block))


def test_the_globals_were_found():
    found = _main_globals()
    assert {"SheetsSkipped", "SheetsSeen", "WritesFailed"} <= found, sorted(found)[:20]


def test_no_other_unit_increments_or_decrements_a_main_global():
    names = _main_globals()
    bad = []
    for pas in sorted(ALTIUM.glob("*.pas")):
        if pas.name in ("Main.pas", "Altium_MCP.pas"):
            continue
        code = re.sub(r"\{[^}]*\}|//[^\n]*", " ",
                      pas.read_text(encoding="utf-8", errors="replace"))
        for m in re.finditer(r"\b(Inc|Dec)\(\s*([A-Za-z_]\w*)\s*[,)]", code):
            if m.group(2) in names:
                local = re.search(rf"(?m)^\s+(?:[\w, ]*\b){m.group(2)}\b[\w, ]*:\s*Integer",
                                  code[:m.start()][-6000:])
                if not local:
                    bad.append(f"{pas.name}: {m.group(0)}")
    assert not bad, bad
