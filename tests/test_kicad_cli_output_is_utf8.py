# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A translated kicad-cli message reaches the caller on any codepage.

kicad-cli writes UTF-8 in the language of the KiCad install. Decoded as the
ANSI codepage on a Korean machine (cp949), its "Failed to load schematic"
left stderr None, and the caller saw a TypeError instead of KiCad's reason.
"""
from __future__ import annotations

import sys

import pytest

from eda_agent.convert.altium_kicad import pipeline

# "Failed to load schematic" as KiCad 10.0 prints it in Korean.
_MESSAGE = "\ud68c\ub85c\ub3c4 \ub85c\ub4dc \uc2e4\ud328"


def _script(code: int) -> str:
    return (f"import sys; sys.stderr.buffer.write({_MESSAGE.encode('utf-8')!r}); "
            f"sys.exit({code})")


def test_a_translated_message_is_decoded():
    done = pipeline._cli(sys.executable, "-c", _script(3))
    assert done.returncode == 3
    assert done.stderr == _MESSAGE
    assert done.stdout == ""


def test_bytes_that_are_not_utf8_do_not_lose_the_output():
    done = pipeline._cli(
        sys.executable, "-c",
        "import sys; sys.stderr.buffer.write(b'before \\xff after')")
    assert done.stderr.startswith("before ")
    assert done.stderr.endswith(" after")


def test_a_failed_netlist_names_kicads_reason(monkeypatch, tmp_path):
    real = pipeline._cli
    monkeypatch.setattr(
        pipeline, "_cli",
        lambda cli, *args, **kw: real(sys.executable, "-c", _script(3)))
    with pytest.raises(RuntimeError, match=_MESSAGE):
        pipeline.netlist("kicad-cli", "bad.kicad_sch", str(tmp_path / "o.xml"))
