# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""No Continue or Break inside the Try part of a Try..Except within a loop.

Measured on AD 26.12.2.8 with a script run on its own:

* ``Continue`` or ``Break`` in the Try part of a Try..Except inside a For
  or While loop does not continue or leave the loop. The loop body goes
  on after the Try (``For I := 1 To 5`` that continues at 3 collected
  12345; one that breaks at 3 collected 12345 too).
* In the Except part, and in the Try part of a Try..Finally, both work
  (1245 and 12).
* A loop wholly inside the Try is not affected, and neither is a one-pass
  ``Repeat ... Until True`` inside the Try, which is how the skips are
  written now: ``Break`` leaves that pass.

PCB_CheckPlacementCollision read the wrong component's box because of it,
and could fall through to a Nil one; a net class lookup ran on past its
match and left the class Nil. So the guard covers every unit: a Continue
or Break is refused when any Try part of a Try..Except lies between it
and its loop, counting a ``Repeat`` as a loop.
"""
from __future__ import annotations

import bisect
import re
from pathlib import Path

import pytest

from tests.pascal_source import strip_comments

_ALT = Path(__file__).resolve().parents[1] / "scripts" / "altium"
_TOKENS = re.compile(
    r"\b(Try|Begin|Case|Asm|End|Continue|Break|Do|Repeat|Until|Except|Finally)\b",
    re.IGNORECASE)


def _code(text: str) -> str:
    """Source without comments or string contents, newlines kept."""
    return re.sub(r"'[^'\n]*'", "''", strip_comments(text))


def loop_exits_inside_a_try(text: str) -> list[int]:
    """Line numbers of each Continue or Break that has the Try part of a
    Try..Except between it and its innermost loop."""
    code = _code(text)
    starts = [m.start() for m in re.finditer("\n", code)]
    stack: list[list] = []
    pending: list[tuple[int, list]] = []
    after_do = False
    for match in _TOKENS.finditer(code):
        word = match.group(1).lower()
        line = bisect.bisect_left(starts, match.start()) + 1
        if word == "do":
            after_do = True
            continue
        if word == "begin":
            stack.append(["loop" if after_do else "begin"])
        elif word == "try":
            stack.append(["try", "open"])
        elif word in ("case", "asm"):
            stack.append([word])
        elif word == "repeat":
            stack.append(["loop"])
        elif word in ("except", "finally"):
            for entry in reversed(stack):
                if entry[0] == "try" and entry[1] == "open":
                    entry[1] = word
                    break
        elif word in ("end", "until"):
            if stack:
                stack.pop()
        elif word in ("continue", "break"):
            loops = [i for i, e in enumerate(stack) if e[0] == "loop"]
            if loops:
                for entry in stack[loops[-1] + 1:]:
                    if entry[0] == "try" and entry[1] == "open":
                        pending.append((line, entry))
        after_do = False
    return sorted({line for line, entry in pending if entry[1] == "except"})


_UNITS = sorted(p for p in _ALT.glob("*.pas") if p.name != "Altium_MCP.pas")


def test_the_units_are_there():
    assert len(_UNITS) > 10


@pytest.mark.parametrize("unit", _UNITS, ids=lambda p: p.name)
def test_no_loop_exit_inside_a_try(unit):
    lines = loop_exits_inside_a_try(unit.read_text(encoding="utf-8", errors="replace"))
    assert not lines, (
        f"{unit.name} lines {lines}: Continue or Break inside the Try part "
        f"of a Try..Except within a loop does not leave the loop in "
        f"DelphiScript. Test outside the Try, or skip with Break out of a "
        f"one-pass Repeat ... Until True inside it.")


# ---- the scanner itself ------------------------------------------------------

_BAD_CONTINUE = """
Procedure P;
Begin
    While Obj <> Nil Do
    Begin
        Try
            If Obj.X = 0 Then
            Begin
                Obj := Next;
                Continue;
            End;
        Except End;
        Obj := Next;
    End;
End;
"""

_BAD_BREAK_FOR = """
Procedure P;
Begin
    For I := 0 To 9 Do
    Begin
        Try
            If A(I) Then Break;
        Except End;
    End;
End;
"""

_BAD_IN_NESTED_EXCEPT = """
Procedure P;
Begin
    For I := 0 To 9 Do
    Begin
        Try
            Try X := 1; Except Continue; End;
        Except End;
    End;
End;
"""

_GOOD = """
Procedure P;
Begin
    For I := 0 To 9 Do
    Begin
        Try
        Repeat
            If A(I) Then Break;
            Try X := 1; Except End;
        Until True;
        Except End;
        Try X := 1; Except Continue; End;
        Try
            If B(I) Then Continue;
        Finally
        End;
        If Found Then Break;
    End;
    Try
        While X Do
        Begin
            If Y Then Break;
        End;
    Except End;
End;
"""

_COMMENTED = """
Procedure P;
Begin
    For I := 0 To 9 Do
    Begin
        Try
            { Continue; Break; }
            S := 'Break; Continue;';
        Except End;
    End;
End;
"""


@pytest.mark.parametrize("source", [_BAD_CONTINUE, _BAD_BREAK_FOR, _BAD_IN_NESTED_EXCEPT])
def test_the_scanner_finds_an_exit_inside_a_try(source):
    assert loop_exits_inside_a_try(source)


def test_the_scanner_passes_the_forms_that_work():
    assert loop_exits_inside_a_try(_GOOD) == []


def test_the_scanner_ignores_comments_and_strings():
    assert loop_exits_inside_a_try(_COMMENTED) == []
