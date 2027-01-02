# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Cross-process plan isolation, backup gates and uncertain outcomes."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from eda_agent import lengths
from eda_agent.layout.track_batch import batch_widths, geometry_job

FILE = r"D:\Boards\A.PcbDoc"
TRACK = {"v": [0, -30, 200000, 30, 50000], "new_width": 5.5,
         "layer": "TopLayer", "net": "BUS A"}
READ = "pcb.get_track_width_preview"
WRITE = "pcb.strict_track_widths"
SAVE = "pcb.save_copy_as"


class Fake:
    def __init__(self, path, fail=""):
        self.config = SimpleNamespace(workspace_dir=path)
        self.calls = []
        self.fail = fail

    async def send_command_async(self, cmd, params, timeout):
        self.calls.append((cmd, params))
        if cmd == SAVE:
            dest = Path(params["target_path"])
            if self.fail != "no_file":
                dest.write_bytes(b"board")
            if self.fail == "changed":
                (dest.parent / "widths.tsv").write_bytes(b"other")
            return dict(written=self.fail != "backup", target=str(dest),
                        source=FILE, open_board_path="other" if self.fail == "moved" else FILE)
        if cmd == "pcb.repour_polygons":
            return dict(repoured=True, rebuilt=1, failed=0, items=[dict(name="plane")])
        assert cmd in (READ, WRITE)
        apply = cmd == WRITE
        assert apply == (params["mode"] == "apply")
        if apply and self.fail == "timeout":
            raise TimeoutError("unknown")
        n = int(params["count"])
        ok = not (self.fail == "stale" or self.fail == "last" and len(self.calls) > 3)
        return dict(ok=ok, mode=params["mode"], file=FILE, requested=n, matched=n if ok else 0,
                    attempted=int(apply)*n, applied=int(apply)*n, verified=int(apply)*n)


@pytest.mark.asyncio
async def test_default_preview_and_unique_files(tmp_path):
    b = Fake(tmp_path)
    a = await batch_widths(b, FILE, [TRACK])
    c = await batch_widths(b, FILE, [TRACK])
    assert [name for name, _ in b.calls] == [READ, READ]
    assert a["ok"] and not a["write_started"] and c["ok"] and a["plan"] != c["plan"]
    assert Path(a["plan"]).read_text("utf-8-sig") == "0\t-30\t200000\t30\t50000\t55000\tTopLayer\tBUS A\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["backup", "moved", "no_file", "changed", "stale"])
async def test_preflight_and_backup_failure_never_start_writing(tmp_path, fail):
    b = Fake(tmp_path, fail)
    reply = await batch_widths(b, FILE, [TRACK], apply=True)
    assert not reply["write_started"] and not reply["ok"]
    assert [name for name, _ in b.calls] == ([READ] if fail == "stale" else [READ, SAVE])


@pytest.mark.asyncio
async def test_backup_before_single_write_and_independent_readback(tmp_path):
    b = Fake(tmp_path)
    d = await batch_widths(b, FILE, [TRACK], apply=True, repour_names=["plane"])
    assert [name for name, _ in b.calls] == [READ, SAVE, WRITE, "pcb.repour_polygons", READ]
    assert b.calls[2][1]["in_path"] == d["plan"]
    assert d["ok"] and d["verified"] == 1 and not d["repour_pending"]
    assert Path(d["backup"]).read_bytes() == b"board"
    assert "\t55000\t50000\t" in Path(b.calls[-1][1]["in_path"]).read_text("utf-8-sig")
    assert Path(d["plan"]).with_name("result.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["timeout", "last"])
async def test_no_retry_after_an_uncertain_edit(tmp_path, fail):
    b = Fake(tmp_path, fail)
    d = await batch_widths(b, FILE, [TRACK], apply=True)
    assert not d["ok"] and d["write_started"] and d["repour_pending"]
    assert sum(cmd == WRITE for cmd, _ in b.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("patch", [
    {"v": [0, 0, 1, 0]}, {"v": [0, 0, 0, 0, 5]}, {"v": [0, 0, 2**31, 0, 5]},
    {"v": [0, 0, 1.5, 0, 5]}, {"net": "bad\tname"}, {"net": ""},
    {"comp": "U1"}, {"in_polygon": True}, {"keepout": True}, {"locked": True}, {"target": False},
    {"new_width": 0}, {"new_width": 5}, {"new_width": float("inf")}, {"k": "arc"},
])
async def test_malformed_row_blocks_the_whole_plan(tmp_path, patch):
    b = Fake(tmp_path)
    with pytest.raises(ValueError):
        await batch_widths(b, FILE, [dict(TRACK, **patch)], apply=True)
    assert not b.calls


@pytest.mark.asyncio
async def test_reversed_duplicate_blocked(tmp_path):
    b = Fake(tmp_path)
    with pytest.raises(ValueError):
        await batch_widths(b, FILE, [TRACK, dict(TRACK, v=[200000, 30, 0, -30, 50000])])
    assert not b.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("board", ["", "A.PcbDoc", "D:relative.PcbDoc", r"D:\a\..\b.PcbDoc"])
async def test_a_width_batch_requires_a_fixed_board(tmp_path, board):
    b = Fake(tmp_path)
    with pytest.raises(ValueError):
        await batch_widths(b, board, [TRACK])
    assert not b.calls


def test_a_board_not_saved_yet_can_be_locked(tmp_path):
    with geometry_job(tmp_path, "PCB1.PcbDoc"):
        with pytest.raises(BlockingIOError):
            with geometry_job(tmp_path, "pcb1.pcbdoc"):
                pytest.fail("two writers")


def test_a_job_folder_goes_unless_it_is_kept(tmp_path):
    with geometry_job(tmp_path, FILE, keep=False) as gone:
        (gone / "geometry_dump.tsv").write_text("x")
    with geometry_job(tmp_path, FILE) as kept:
        pass
    assert not gone.exists() and kept.is_dir()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [READ, SAVE, WRITE, "pcb.repour_polygons"])
async def test_bridge_write_warning_overrides_success(tmp_path, command):
    class WarningBridge(Fake):
        async def send_command_async(self, cmd, params, timeout):
            result = await super().send_command_async(cmd, params, timeout)
            if cmd == command:
                result.update(writes_failed=1)
            return result

    b = WarningBridge(tmp_path)
    d = await batch_widths(b, FILE, [TRACK], apply=True, repour_names=["plane"])
    assert not d["ok"]
    assert d["write_started"] == (command not in (READ, SAVE))
    assert sum(cmd == WRITE for cmd, _ in b.calls) == int(d["write_started"])


def test_board_lock_and_release(tmp_path):
    with geometry_job(tmp_path, FILE) as a:
        with pytest.raises(BlockingIOError):
            with geometry_job(tmp_path, "d:/BOARDS/a.pcbdoc"):
                pytest.fail("two writers")
        with geometry_job(tmp_path, r"D:\Boards\B.PcbDoc") as b:
            assert a != b
    with geometry_job(tmp_path, FILE) as c:
        assert c != a


def test_mm_session_preserves_raw_key_and_scales_only_new_width():
    args = {"changes": [dict(TRACK, new_width=0.127)]}
    edit = lengths.args_in("pcb_batch_track_widths", args, "mm", args)["changes"][0]
    assert edit["v"] == TRACK["v"] and edit["new_width"] == pytest.approx(5)
    opts = {"bounds": [2.54, 2.54, 5.08, 5.08], "min_width": 0.127, "clearance": 0.1016}
    converted = lengths.args_in("pcb_check_window", opts, "mm", opts)
    assert converted["bounds"] == pytest.approx([100, 100, 200, 200])
    assert converted["min_width"] == pytest.approx(5) and converted["clearance"] == pytest.approx(4)
