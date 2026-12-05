# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A field named by its label gets the text, not the label (#521).

On a Windows Open dialog, "File name:" is a static label; the text went
into the label, the real field inside the combo box after it stayed
empty, and Open did nothing. Its Open button sends IDOK, and is no plain
button handle, so it is sent that way.
"""
from __future__ import annotations

import types

import pytest

from eda_agent.ui import controls

# hwnd -> (class, next sibling, children)
_TREE = {
    10: ("Static", 11, []),            # "File name:"
    11: ("ComboBoxEx32", 12, [13, 14]),
    13: ("ComboBox", 0, [14]),
    14: ("Edit", 0, []),
    12: ("ComboBox", 0, []),
    20: ("Static", 21, []),            # a label with only labels after it
    21: ("Static", 0, []),
    30: ("Edit", 0, []),
}


@pytest.fixture
def fake_windows(monkeypatch):
    fake = types.SimpleNamespace(
        GetClassName=lambda h: _TREE[h][0],
        GetWindow=lambda h, _rel: _TREE[h][1],
        EnumChildWindows=lambda h, cb, extra: [cb(c, extra) for c in _TREE[h][2]])
    monkeypatch.setattr(controls, "win32gui", fake, raising=False)
    monkeypatch.setattr(controls, "win32con", types.SimpleNamespace(GW_HWNDNEXT=2), raising=False)


def test_a_label_gives_way_to_the_edit_inside_the_combo_after_it(fake_windows):
    assert controls.text_field(10) == 14


def test_an_edit_is_its_own_field(fake_windows):
    assert controls.text_field(30) == 30


def test_a_label_with_no_field_after_it_gives_nothing(fake_windows):
    assert controls.text_field(20) == 0


def test_the_open_button_is_sent_as_idok():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "src" / "eda_agent" / "tools"
           / "uiauto.py").read_text(encoding="utf-8")
    body = src[src.index("async def app_press_dialog_button"):]
    body = body[:body.index("is not a button on")]
    assert "windows.is_file_dialog(target.hwnd)" in body
    assert "windows.send_ok(target.hwnd)" in body
    setter = src[src.index("async def app_set_dialog_control"):]
    setter = setter[:setter.index("async def ", 30)]
    assert "controls.text_field(found[\"hwnd\"])" in setter
