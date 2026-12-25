# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Viewer mode is read from the title of the Altium the bridge runs in."""
from __future__ import annotations

import pytest

from eda_agent.ui import windows
from eda_agent.ui.windows import Window, in_viewer_mode

_OWNER = "EDA Agent MCP"


@pytest.mark.skipif(not windows.available(), reason="pywin32 not importable")
@pytest.mark.parametrize("title, pid, viewer", [
    ("Pr3.PrjPcb - Altium Designer Develop - Viewer", 100, True),
    ("Altium Designer - Viewer", 100, True),
    ("Pr3.PrjPcb - Altium Designer Develop", 100, False),
    ("Lens - Viewer - Altium Designer", 100, False),
    ("Lens - Viewer", 100, False),
    ("Pr3.PrjPcb - Altium Designer Develop - Viewer", 200, False),
])
def test_the_title_of_the_scripted_altium_decides(monkeypatch, title, pid, viewer):
    wins = [Window(1, "TScriptForm", _OWNER, 100), Window(2, "TDocumentForm", title, pid)]
    monkeypatch.setattr(windows, "enumerate_windows",
                        lambda pid=None, visible_only=True: list(wins))
    monkeypatch.setattr(windows.win32gui, "IsWindowVisible", lambda h: True)
    assert in_viewer_mode(_OWNER) is viewer
