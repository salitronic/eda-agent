# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""pcb_autoroute_apply passes on what the repour answered. It dropped the
reply and said ``repoured: true``, also when a pour had failed or was
shelved and still lay as it was before the new copper."""

from __future__ import annotations

import pytest

from tests.layout.test_autoroute_tools import (
    BOARD_FILE, _apply_tool, _Bridge, _finished_job, _poured_board,
)


class _Repour(_Bridge):
    """Answers the repour as PCB_RepourPolygons does: a pour that failed is
    a count in a success reply, not an error."""

    def __init__(self, **counts):
        super().__init__(focused=BOARD_FILE)
        self.reply = {"rebuilt": 0, "shelved": 0, "failed": 0, **counts}
        self.reply["repoured"] = self.reply["rebuilt"] > 0 and self.reply["failed"] == 0

    async def send_command_async(self, command, params=None, timeout=None):
        if command == "pcb.repour_polygons":
            return self.reply
        return await super().send_command_async(command, params, timeout)


@pytest.mark.asyncio
@pytest.mark.parametrize("counts, repoured, stale", [
    ({"rebuilt": 2}, True, 0),
    ({"rebuilt": 1, "failed": 1}, False, 1),
    ({"shelved": 2}, False, 2),
    ({"rebuilt": 1, "shelved": 1}, True, 1),
    ({}, False, 0),                         # planes only: no polygon to repour
])
async def test_the_reply_and_the_live_view_say_what_was_repoured(
        monkeypatch, tmp_path, counts, repoured, stale):
    from eda_agent.design import live
    said = []
    monkeypatch.setattr(live, "publish_applied", lambda version, note, **k: said.append(note))
    tool = _apply_tool(monkeypatch, tmp_path, _Repour(**counts))
    out = await tool(job_id=_finished_job(_poured_board()), expect_file=BOARD_FILE,
                     checkpoint=False)
    assert out["repoured"] is repoured
    assert out["repour"] == {"rebuilt": 0, "shelved": 0, "failed": 0, **counts}
    warned = [n for n in out["notes"] if "were not repoured" in n]
    assert len(warned) == (1 if stale else 0)
    assert ("pours rebuilt" in said[0]) is (repoured and not stale)
    assert (f"{stale} polygon(s) not repoured" in said[0]) is bool(stale)
