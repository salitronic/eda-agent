# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A ``not_built`` number put among drawing_dims is sent to drawing_numbers.

A number the drawing prints that measures nothing built is given in
``drawing_numbers`` as ``{mm, not_built: "what it measures"}``. Put in
``drawing_dims`` instead, it was refused with "a drawing dimension needs
from and to", which names neither the mistake nor the place it belongs.
"""
from __future__ import annotations

import pytest

from eda_agent.design.landpattern.drawing_dims import (
    read_dims, read_not_built, read_numbers)
from eda_agent.design.landpattern.spec import SpecError

_NOT_BUILT = {"mm": 0.25, "not_built": "a keep-out line to the body edge"}


def test_the_refusal_names_drawing_numbers():
    with pytest.raises(SpecError) as refused:
        read_dims([_NOT_BUILT])
    said = str(refused.value)
    assert "drawing_numbers" in said and "not_built" in said
    assert "needs from and to" not in said


def test_it_is_refused_whatever_else_the_entry_holds():
    with pytest.raises(SpecError, match="drawing_numbers"):
        read_dims([{**_NOT_BUILT, "from": "1", "to": "2", "axis": "x"}])


def test_a_dimension_without_ends_is_refused_as_before():
    with pytest.raises(SpecError, match="needs from and to"):
        read_dims([{"mm": 2.54, "axis": "x"}])


def test_the_number_is_still_read_where_it_belongs():
    assert read_not_built([_NOT_BUILT, 2.54]) == [
        {"mm": 0.25, "what": "a keep-out line to the body edge"}]
    assert read_numbers([_NOT_BUILT, 2.54]) == (2.54,)
