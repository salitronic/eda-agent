# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Only reviewed assembler transforms may enter a placement draft."""
import asyncio
import csv
import json

import pytest

from eda_agent.export.assembly_cpl import prepare_cpl
from eda_agent.tools import project


@pytest.fixture
def example(tmp_path):
    source = tmp_path / "PP.csv"
    source.write_text(
        'Altium Designer Pick and Place Locations\nUnits used: mm\n\n'
        'Designator,Comment,Layer,Footprint,Center-X(mm),Center-Y(mm),Rotation,Description\n'
        'U1,Chip,TopLayer,QFN,10,20,180,"IC, SMD"\n'
        'U2,Chip,BottomLayer,QFN,30,40,0,IC\n'
        'J1,Header,TopLayer,HDR,4,5,0,Part\n'
        'R2,omit,BottomLayer,RR,7,9,180,Part\n', encoding="utf-8-sig")
    config = {
        "version": 1, "assembler": "example", "file_angles": "component-side-ccw",
        "rules": [{"footprint": "QFN", "mpn": "X,1", "turn_deg": -90, "offset_mm": [1, 2]}],
        "boards": {"PP.csv": {
            "U1": dict(role="place", comment="Chip", footprint="QFN", side="Top", mpn="X,1"),
            "U2": dict(role="place", comment="Chip", footprint="QFN", side="Bottom", mpn="X,1"),
            "J1": dict(role="hand", comment="Header", footprint="HDR", side="Top"),
            "R2": dict(role="omit", comment="omit", footprint="RR", side="Bottom"),
        }},
    }
    profile = tmp_path / "profile.json"
    dest = tmp_path / "out"

    def run(fn=prepare_cpl):
        profile.write_text(json.dumps(config), encoding="utf-8")
        return fn(str(source), str(profile), str(dest))

    return source, config, dest, run


def rows(filename):
    with open(filename, encoding="utf-8", newline="") as stream:
        return {r["Designator"]: r for r in csv.DictReader(stream)}


def test_frame_offset_and_repeat_protection(example):
    source, _, dest, run = example
    before = source.read_bytes()
    result = run()
    assert result["ok"] and result["placed"] == 2 and result["review_required"]
    assert result["omitted"] == ["R2"] and result["hand"] == ["J1"]
    data = rows(result["draft_path"])
    assert set(data) == {"U1", "U2"}
    assert data["U1"]["MPN"] == "X,1"
    assert data["U1"]["Rotation"] == data["U2"]["Rotation"] == "90"
    assert [data[k]["Mid X (mm)"] for k in data] == ["8.0000", "32.0000"]
    assert [data[k]["Mid Y (mm)"] for k in data] == ["21.0000", "41.0000"]
    assert rows(result["review_path"])["U2"]["Face_X_mm"] == "-32.0"
    assert not run()["ok"] and source.read_bytes() == before
    assert not prepare_cpl(result["draft_path"], str(dest.parent / "profile.json"),
                           str(dest.parent / "second"))["ok"]


def test_bottom_file_frame_and_nonorthogonal_override(example):
    source, config, _, run = example
    source.write_text(source.read_text(encoding="utf-8-sig").replace("30,40,0", "30,40,356"))
    config["file_angles"] = "board-top-ccw"
    config["boards"]["PP.csv"]["U2"]["override"] = {"turn_deg": 0, "offset_mm": [0, 0]}
    result = run()
    assert rows(result["draft_path"])["U2"]["Rotation"] == "356"
    assert rows(result["review_path"])["U2"]["Face_deg"] == "184.0"


@pytest.mark.parametrize("mistake", ["extra", "removed", "duplicate", "mpn", "side", "unit",
                                     "nan", "conflict", "footprint", "role", "comment"])
def test_drift_fails_before_writing(example, mistake):
    source, config, dest, run = example
    data = source.read_text(encoding="utf-8-sig")
    changes = {"extra": data + "D1,x,TopLayer,S,1,1,0,x\n",
               "removed": data.rsplit("R2,", 1)[0],
               "duplicate": data + "u1,x,TopLayer,S,1,1,0,x\n",
               "unit": data.replace("(mm)", "(mil)"), "nan": data.replace(",30,", ",NaN,")}
    if mistake in changes:
        source.write_text(changes[mistake])
    elif mistake == "conflict":
        config["rules"] *= 2
    else:
        config["boards"]["PP.csv"]["U1"][mistake] = "unknown"
    assert not run()["ok"] and not dest.exists()


def test_mcp_export_preserves_formula_safety(example):
    _, config, _, run = example
    for ref in ("U1", "U2"):
        config["boards"]["PP.csv"][ref]["mpn"] = "=1+2"
    config["rules"][0]["mpn"] = "=1+2"
    tools = {}

    class Registry:
        def tool(self, *args, **kwargs):
            def register(fn):
                tools[fn.__name__] = fn
                return fn
            return register

    project.register_project_tools(Registry())
    result = run(lambda *a: asyncio.run(tools["proj_prepare_assembly_cpl"](*a)))
    for key in ("draft_path", "review_path"):
        assert rows(result[key])["U1"]["MPN"] == "'=1+2"


@pytest.mark.parametrize("offset", ["12", {"1": 0, "2": 0}, [1], [1, 2, 3]])
def test_reject_malformed_offset(example, offset):
    _, config, dest, run = example
    config["rules"][0]["offset_mm"] = offset
    assert not run()["ok"]
    assert not dest.exists()


def test_a_report_in_the_windows_code_page_is_read(example):
    source, config, _, run = example
    text = source.read_text(encoding="utf-8-sig").replace("U1,Chip", "U1,1% \u00b5Chip")
    source.write_bytes(text.replace(",10,20,180,", ",-10,20,360,").encode("cp1252"))
    config["boards"]["PP.csv"]["U1"]["comment"] = "1% \u00b5Chip"
    result = run()
    assert result["ok"], result
    data = rows(result["draft_path"])["U1"]
    assert (data["Mid X (mm)"], data["Mid Y (mm)"], data["Rotation"]) == (
        "-8.0000", "19.0000", "270")


def test_the_tool_is_listed_as_offline_and_as_writing_files():
    from eda_agent.tools.metadata import interaction_of, maturity_of

    assert maturity_of("proj_prepare_assembly_cpl", "project") == "offline"
    assert interaction_of("proj_prepare_assembly_cpl", "project") == "silent"
