# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""An edit is refused, and says why, while Altium runs as a viewer.

In Viewer mode Altium opens designs but does not change them: MEASURED on
AD 26.12, a board edit answered success and changed nothing, a sheet
edit could not be saved, and a project parameter was written as usual.
"""
from __future__ import annotations

import asyncio

import pytest

from eda_agent.bridge import AltiumBridge
from eda_agent.safety import refuse_in_viewer
from eda_agent.ui import windows


@pytest.mark.parametrize("command, params", [
    ("generic.modify_objects", {}), ("generic.delete_objects", {}),
    ("generic.create_object", {}), ("generic.place_wires", {}),
    ("pcb.place_tracks", {}), ("pcb.place_via", {}), ("pcb.create_design_rule", {}),
    ("library.create_symbol", {}), ("library.create_footprint", {}),
    ("application.create_document", {}), ("application.save_all", {}),
    ("application.save_document", {"file_path": "C:\\p\\a.SchDoc"}),
    ("project.annotate", {}), ("project.update_pcb", {}),
    ("generic.run_process", {"process_name": "PCB:Clear"}),
    ("pcb.layer_stacks", {"action": "add"}),
])
def test_what_a_viewer_cannot_do_is_refused(command, params):
    assert "Viewer mode" in refuse_in_viewer(command, params)


@pytest.mark.parametrize("command, params", [
    ("generic.query_objects", {}), ("pcb.get_components", {}), ("pcb.run_drc", {}),
    ("pcb.focus_board", {}), ("pcb.set_layer_visibility", {}),
    ("pcb.layer_stacks", {"action": "list"}), ("pcb.save_board_text", {}),
    ("application.ping", {}), ("application.set_active_document", {}),
    ("application.close_document", {}), ("application.execute_menu", {}),
    ("application.save_document", {"file_path": "C:\\p\\a.PrjPcb"}),
    ("project.set_parameter", {}), ("project.save", {}), ("project.run_outjob", {}),
    ("generic.run_process", {"process_name": "PCB:Zoom"}),
    ("generic.run_process", {"process_name": "Client:SetupPreferences"}),
])
def test_what_a_viewer_can_do_still_runs(command, params):
    assert refuse_in_viewer(command, params) is None


@pytest.fixture
def bridge(monkeypatch):
    b = AltiumBridge()
    b.sent = []
    monkeypatch.setattr(b, "is_altium_running", lambda: True)
    monkeypatch.setattr(b, "_ensure_keepalive", lambda: None)

    def execute(command, params, timeout):
        b.sent.append(command)
        return {"ok": True}
    monkeypatch.setattr(b, "_execute_command", execute)
    return b


def test_an_edit_is_not_sent_to_a_viewer_and_a_read_is(monkeypatch, bridge):
    monkeypatch.setattr(windows, "in_viewer_mode", lambda owner: True)
    for reply in (bridge.send_command("pcb.place_tracks", {}),
                  asyncio.run(bridge.send_command_async("pcb.place_tracks", {}))):
        assert reply["success"] is False
        assert reply["error"]["code"] == "ALTIUM_VIEWER_MODE"
    assert bridge.sent == []
    assert bridge.send_command("pcb.get_components", {}) == {"ok": True}


def test_every_item_of_a_bulk_edit_gives_the_reason(monkeypatch, bridge):
    monkeypatch.setattr(windows, "in_viewer_mode", lambda owner: True)
    out = asyncio.run(bridge.send_bulk_async("pcb.place_via", [{"x": 1}, {"x": 2}]))
    assert [(ok, exc.code) for ok, exc in out] == [(False, "ALTIUM_VIEWER_MODE")] * 2
    assert bridge.sent == []


def test_a_licensed_altium_takes_the_edit(bridge):
    assert bridge.send_command("pcb.place_tracks", {}) == {"ok": True}
    assert bridge.sent == ["pcb.place_tracks"]
