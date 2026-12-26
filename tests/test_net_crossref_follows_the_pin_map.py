# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The net cross-check matches a pin with the pads its footprint's map names."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "altium"


def _routine(unit: str, name: str) -> str:
    text = (SCRIPTS / unit).read_text(encoding="utf-8", errors="replace")
    start = text.index(f"Function {name}(")
    return text[start:text.index("\nEnd;", start) + 5]


def test_the_pads_of_a_pin(tmp_path):
    fpc = shutil.which("fpc")
    if not fpc:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    helper = _routine("Utils.pas", "PadKeysOfPin").replace(", -1)", ", [rfReplaceAll])")
    program = """program padkeys;
{$mode delphi}
uses SysUtils;
@@
procedure Check(Got, Want: String; Code: Integer);
begin
  if Got <> Want then begin WriteLn(Code, ': ', Got); Halt(Code); end;
end;
begin
  Check(PadKeysOfPin('', 'U1', '4'), ',U1.4,', 1);
  Check(PadKeysOfPin('(A:2),(K:1)', 'D7', 'K'), ',D7.1,', 2);
  Check(PadKeysOfPin('(1:5),(2:2, 3, 4)', 'U1', '2'), ',U1.2,U1.3,U1.4,', 3);
  Check(PadKeysOfPin('(1:5),(11:6)', 'U1', '11'), ',U1.6,', 4);
  Check(PadKeysOfPin('(11:6)', 'U1', '1'), ',U1.1,', 5);
  Check(PadKeysOfPin('(a1:7)', 'U1', 'A1'), ',U1.7,', 6);
  Check(PadKeysOfPin('(1:)', 'U1', '1'), ',U1.1,', 7);
end.
""".replace("@@", helper)
    source = tmp_path / "padkeys.pas"
    source.write_text(program, encoding="utf-8")
    built = subprocess.run([fpc, str(source)], cwd=tmp_path, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    ran = subprocess.run([str(source.with_suffix(".exe" if os.name == "nt" else ""))],
                         capture_output=True, text=True)
    assert ran.returncode == 0, ran.stdout


def test_both_comparisons_read_the_map():
    assert "PadKeysOfPin(PinMap" in _routine("Generic.pas", "Gen_CrossRefNet")
    assert "CompiledPinMap(Comp)" in _routine("Project.pas", "ConnectivityEntries")
