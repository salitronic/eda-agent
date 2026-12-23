# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""CSV cells that a spreadsheet shows as text.

Names, comments and materials in a design come from whoever drew it, and a
spreadsheet runs a cell that starts like a formula. Every CSV writer passes
design text through here.

Pure: no Altium, no bridge.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

# The full-width forms start a formula in some spreadsheet locales.
_FORMULA_START = "=@+-＝＠＋－"

# A sign followed only by these cannot call a function, open a link or reach
# another file, so +3V3, -12V and -0.5 keep their exact text.
_PLAIN_SIGNED = re.compile(r"[+-][\w .+\-/#~]*")


def text_cell(value: Any) -> str:
    """The value as text, with a leading apostrophe if it would run as a formula."""
    text = "" if value is None else str(value)
    start = text.lstrip()
    if start and start[0] in _FORMULA_START and not _PLAIN_SIGNED.fullmatch(text):
        return "'" + text
    return text


def original_text(cell: str) -> str:
    """The value ``text_cell`` was given, from the cell it wrote."""
    rest = cell[1:]
    return rest if cell.startswith("'") and text_cell(rest) == cell else cell


def csv_field(value: Any) -> str:
    """One CSV field, quoted only when needed (comma, quote, line end)."""
    text = text_cell(value)
    if any(ch in text for ch in (",", '"', "\n", "\r")):
        return '"' + text.replace('"', '""') + '"'
    return text


def csv_row(fields: Iterable[Any]) -> str:
    """One CSV line, without its line end."""
    return ",".join(csv_field(f) for f in fields)
