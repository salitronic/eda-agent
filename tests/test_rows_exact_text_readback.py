# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Vincent Himpe <vincent.himpe@gmail.com>
"""A rows write reads every written field back; free text must compare
exactly there.

The footprint pad writer and the footprint text writer both write a
case-only change (pad "a1" to "A1", text "rev a" to "REV A"), but their
read-backs compared text ignoring case, so a change Altium did not take
was reported as written, ok true. A read-back that cannot tell the value
asked for from the value kept lets data go wrong without a word. Guards
and words from a list (pad shape, hole type, stack mode, booleans) keep
ignoring case, as the contract says.

The two compares are pure routines, run here under Free Pascal with the
core helpers they call; their use in the writers is checked in the source.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _code(unit: str) -> str:
    return (ALTIUM / unit).read_text(encoding="utf-8", errors="replace")


def _strip(body: str) -> str:
    return re.sub(r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*",
                  lambda m: m[0] if m[0].startswith("'") else " ", body, flags=re.S)


def _routine(unit: str, name: str) -> str:
    code = _code(unit)
    start = re.search(rf"(?m)^Function {name}\b", code)
    assert start, f"missing {name} in {unit}"
    end = re.search(r"(?m)^End;", code[start.start():])
    return _strip(code[start.start():start.start() + end.end()])


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_pad_and_via_read_back_uses_the_exact_compare():
    check = _flat(_routine("RowsPadVia.pas", "RowsPVCheck"))
    assert "Eq := RowsPVReadBackSame(Key, FieldType, Have, Value);" in check
    assert "UpperCase(Have)" not in check


def test_the_text_and_arc_read_back_uses_the_exact_compare():
    write = _flat(_routine("RowsPcbLibMore.pas", "RowsPcbLibMoreWrite"))
    assert ("Else If Not RowsPcbLibMoreReadBackSame(Key, FTypes.Strings[F], Have, Value) Then"
            in write)
    # the guard keeps ignoring case (the contract): it is the other compare
    assert write.count("RowsCondHolds(") == 1
    assert write.index("RowsCondHolds(") < write.index("RowsPcbLibMoreReadBackSame(")


_LIFTED = [
    ("Utils.pas", "IsFloatStr"), ("Utils.pas", "StrToFloatDef"), ("Utils.pas", "FilterOpPos"), ("Utils.pas", "FilterOpText"),
    ("Utils.pas", "FilterWildMatch"), ("Utils.pas", "FilterOpHolds"),
    ("RowsCore.pas", "RowsIntStr"), ("RowsCore.pas", "RowsCondHolds"),
    ("RowsPadVia.pas", "RowsPVReadBackSame"),
    ("RowsPcbLibMore.pas", "RowsPcbLibMoreReadBackSame"),
]

CHECKS = [
    # pad name: exact
    "RowsPVReadBackSame('name', 's', 'A1', 'A1')",
    "not RowsPVReadBackSame('name', 's', 'a1', 'A1')",       # a rename that did not take
    "not RowsPVReadBackSame('name', 's', 'A1', 'a1')",
    # words from a list and booleans: ignoring case, as written
    "RowsPVReadBackSame('shape', 's', 'Rectangular', 'rectangular')",
    "RowsPVReadBackSame('stack_mode', 's', 'SIMPLE', 'simple')",
    "RowsPVReadBackSame('plated', 'b', 'true', 'TRUE')",
    "not RowsPVReadBackSame('shape', 's', 'round', 'rectangular')",
    # numbers: canonical text
    "RowsPVReadBackSame('x_size', 'l', '196850', '196850')",
    "not RowsPVReadBackSame('x_size', 'l', '196851', '196850')",
    # footprint text: exact
    "RowsPcbLibMoreReadBackSame('text', 's', 'REV A', 'REV A')",
    "not RowsPcbLibMoreReadBackSame('text', 's', 'rev a', 'REV A')",
    "not RowsPcbLibMoreReadBackSame('text', 's', '', 'REV A')",
    # the rest of an arc / text as a guard compares
    "RowsPcbLibMoreReadBackSame('width', 'l', '1500', '1500')",
    "not RowsPcbLibMoreReadBackSame('width', 'l', '1501', '1500')",
    "RowsPcbLibMoreReadBackSame('mirrored', 'b', 'false', 'FALSE')",
]

_SHIM = r"""
{ Altium's StringReplace takes its flags as an integer (-1 = all). }
function StringReplace(S, OldP, NewP: String; Flags: Integer): String; overload;
begin
  Result := SysUtils.StringReplace(S, OldP, NewP, [rfReplaceAll, rfIgnoreCase]);
end;
""".rstrip()


def test_the_compares_under_free_pascal(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    lifted = [_routine(u, n) for u, n in _LIFTED]
    checks = [f"  if not ({c}) then Halt({i});" for i, c in enumerate(CHECKS, 1)]
    program = "\n".join([
        "program rowsreadback;", "{$mode delphi}", "uses SysUtils, Classes;",
        _SHIM, *lifted, "begin", *checks, "end.",
    ])
    path = tmp_path / "rowsreadback.pas"
    path.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, str(path)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout[-4000:] + built.stderr
    exe = tmp_path / ("rowsreadback.exe" if os.name == "nt" else "rowsreadback")
    ran = subprocess.run([str(exe)], capture_output=True, text=True)
    if ran.returncode:
        n = ran.returncode
        pytest.fail(f"check {n} failed: {CHECKS[n - 1] if n <= len(CHECKS) else '?'}")
