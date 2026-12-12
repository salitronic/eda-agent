# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Database-library (DbLib) alternate links, DbLib parameter sync, and
stripping the '@<Variant>' suffix Altium appends to Comp.DM_UniqueId
when a variant is active."""
from __future__ import annotations

import asyncio
from pathlib import Path

from eda_agent.tools import project

ALTIUM = Path(__file__).resolve().parents[1] / "scripts" / "altium"
PROJECT = (ALTIUM / "Project.pas").read_text(encoding="utf-8-sig")


def _routine(name: str) -> str:
    at = PROJECT.index(f"Function {name}(")
    return PROJECT[at:PROJECT.index("\nEnd;", at)]


class _FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def wrap(fn):
            self.tools[fn.__name__] = fn
            return fn
        return wrap


class _FakeBridge:
    def __init__(self, replies=None):
        self.sent = []
        self._replies = dict(replies or {})

    async def send_command_async(self, command, params, timeout=60.0):
        self.sent.append((command, dict(params)))
        reply = self._replies.get(command, {"ok": True})
        return reply(params) if callable(reply) else reply


def _setup(monkeypatch, replies=None):
    mcp = _FakeMCP()
    bridge = _FakeBridge(replies)
    monkeypatch.setattr(project, "get_bridge", lambda: bridge)
    project.register_project_tools(mcp)
    return mcp.tools["proj_set_component_variation"], bridge


def test_dblib_alternate_requires_table_and_library(monkeypatch):
    fn, bridge = _setup(monkeypatch)
    # .DbLib without table would write a broken kind=2 link; refused.
    res = asyncio.run(fn(
        variant="Lite", designator="R1", kind="alternate",
        alternate_part="RC0603FR-0710KL", alternate_library="Parts.DbLib",
    ))
    assert res["ok"] is False and "alternate_db_table" in res["reason"]
    assert bridge.sent == []

    # Table without library is refused.
    res = asyncio.run(fn(
        variant="Lite", designator="R1", kind="alternate",
        alternate_part="RC0603FR-0710KL", alternate_db_table="Resistor$",
    ))
    assert res["ok"] is False and bridge.sent == []

    # Table on non-alternate is refused.
    res = asyncio.run(fn(
        variant="Lite", designator="R1", kind="not_fitted",
        alternate_library="Parts.DbLib", alternate_db_table="Resistor$",
    ))
    assert res["ok"] is False and bridge.sent == []


_ROW = {"found": True, "match_count": 1, "scan_capped": False,
        "footprints": [{"ref": "R0805"}],
        "fields": {"Value": "100R", "Footprint Ref": "R0805"}}


def test_dblib_named_without_folder_is_found_in_the_project(monkeypatch):
    # Without its row the entry kept the parameters of the alternate it
    # had before: the new Comment beside the old Value.
    lib_path = r"C:\Lib\Parts.DbLib"
    fn, bridge = _setup(monkeypatch, replies={
        "project.get_documents": [
            {"file_name": "Main.SchDoc", "file_path": r"C:\P\Main.SchDoc"},
            {"file_name": "Parts.DbLib", "file_path": lib_path}],
        "library.get_dblib_record": _ROW,
    })
    asyncio.run(fn(
        variant="Lite", designator="R12", kind="alternate",
        alternate_part="RC0805FR-07100RL", project_path=r"C:\P\P.PrjPcb",
        alternate_library="parts.dblib", alternate_db_table="Resistor$",
    ))
    assert bridge.sent[0] == ("project.get_documents",
                              {"project_path": r"C:\P\P.PrjPcb"})
    assert bridge.sent[1] == ("library.get_dblib_record", {
        "library_path": lib_path, "table": "Resistor$",
        "key": "RC0805FR-07100RL"})
    cmd, sent = bridge.sent[2]
    assert cmd == "project.set_component_variation"
    assert sent["alternate_library"] == lib_path
    pairs = dict(i.split("=", 1) for i in sent["set_parameters"].split("~~"))
    assert pairs["Value"] == "100R"


def test_dblib_named_without_folder_is_found_among_installed(monkeypatch):
    lib_path = r"C:\Lib\Parts.DbLib"
    fn, bridge = _setup(monkeypatch, replies={
        "project.get_documents": [],
        "library.get_installed_libraries": {"libraries": [
            {"library_path": r"C:\Lib\Other.IntLib"},
            {"library_path": lib_path}]},
        "library.get_dblib_record": _ROW,
    })
    asyncio.run(fn(
        variant="Lite", designator="R12", kind="alternate",
        alternate_part="RC0805FR-07100RL",
        alternate_library="Parts.DbLib", alternate_db_table="Resistor$",
    ))
    assert [c for c, _ in bridge.sent] == [
        "project.get_documents", "library.get_installed_libraries",
        "library.get_dblib_record", "project.set_component_variation"]
    assert bridge.sent[3][1]["alternate_library"] == lib_path


def test_dblib_named_without_folder_and_found_nowhere_is_refused(monkeypatch):
    fn, bridge = _setup(monkeypatch, replies={
        "project.get_documents": [],
        "library.get_installed_libraries": {"libraries": []},
    })
    res = asyncio.run(fn(
        variant="Lite", designator="R12", kind="alternate",
        alternate_part="RC0805FR-07100RL",
        alternate_library="Parts.DbLib", alternate_db_table="Resistor$",
    ))
    assert res["ok"] is False and res["error"] == "DBLIB_NOT_FOUND"
    assert "project.set_component_variation" not in [c for c, _ in bridge.sent]


def test_dblib_full_path_verifies_row_and_populates_parameters(monkeypatch):
    row = {
        "found": True,
        "match_count": 1,
        "scan_capped": False,
        "symbol_ref": "RC0805FR-07100RL",
        "footprints": [{"ref": "R0805", "library": "Resistors.PcbLib"}],
        "fields": {
            "PartNr": "RC0805FR-07100RL",
            "Value": "100R",
            "MPN": "RC0805FR-07100RL",
            "Manufacturer": "Yageo",
            "Library Ref": "RC0805FR-07100RL",
            "Library Path": "Resistors.SchLib",
            "Footprint Ref": "R0805",
            "Footprint Path": "Resistors.PcbLib",
            "Comment": "ignored",
        },
    }
    lib_path = r"C:\Lib\Parts.DbLib"
    fn, bridge = _setup(monkeypatch, replies={"library.get_dblib_record": row})
    asyncio.run(fn(
        variant="Lite", designator="R12", kind="alternate",
        alternate_part="RC0805FR-07100RL",
        alternate_library=lib_path,
        alternate_db_table="Resistor$",
    ))
    assert len(bridge.sent) == 2
    assert bridge.sent[0] == ("library.get_dblib_record", {
        "library_path": lib_path, "table": "Resistor$", "key": "RC0805FR-07100RL",
    })
    cmd, sent = bridge.sent[1]
    assert cmd == "project.set_component_variation"
    assert sent["alternate_footprint"] == "R0805"
    assert sent["alternate_db_table"] == "Resistor$"
    pairs = dict(item.split("=", 1) for item in sent["set_parameters"].split("~~"))
    assert pairs["Value"] == "100R"
    assert pairs["MPN"] == "RC0805FR-07100RL"
    assert pairs["Manufacturer"] == "Yageo"
    assert pairs["Database Table Name"] == "Resistor$"
    assert pairs["Library Reference"] == "RC0805FR-07100RL"
    assert pairs["Footprint"] == "R0805"
    # DbLib link columns must not leak as schematic parameters.
    for excluded in ("Library Ref", "Library Path", "Footprint Ref", "Footprint Path", "Comment"):
        assert excluded not in pairs


def test_dblib_full_path_refuses_missing_or_ambiguous_row(monkeypatch):
    lib_path = r"C:\Lib\Parts.DbLib"
    fn, bridge = _setup(monkeypatch, replies={"library.get_dblib_record": {"found": False}})
    res = asyncio.run(fn(
        variant="Lite", designator="R1", kind="alternate",
        alternate_part="NO_SUCH_PART",
        alternate_library=lib_path, alternate_db_table="Resistor$",
    ))
    assert res["ok"] is False and res["error"] == "DBLIB_ROW_NOT_FOUND"
    assert len(bridge.sent) == 1  # never sent set_component_variation

    fn, bridge = _setup(monkeypatch, replies={
        "library.get_dblib_record": {"found": True, "match_count": 2, "scan_capped": False},
    })
    res = asyncio.run(fn(
        variant="Lite", designator="R1", kind="alternate",
        alternate_part="DUP_PART",
        alternate_library=lib_path, alternate_db_table="Resistor$",
    ))
    assert res["ok"] is False and res["error"] == "DBLIB_KEY_NOT_UNIQUE"
    assert len(bridge.sent) == 1


def test_pascal_strips_variant_suffix_and_writes_dblib_kind_3():
    # Helpers must be declared before Proj_SetComponentVariation (no forward decls).
    setter_at = PROJECT.index("Function Proj_SetComponentVariation(")
    for helper in ("Function BaseComponentUniqueId(",
                   "Function ResolveDbLibPath(",
                   "Procedure SplitTildes(",
                   "Function ParamVariationIndex("):
        assert PROJECT.index(helper) < setter_at

    base_fn = _routine("BaseComponentUniqueId")
    assert "Pos('@', RawId)" in base_fn

    setter = _routine("Proj_SetComponentVariation")
    assert "BaseComponentUniqueId(Comp.DM_UniqueId)" in setter
    assert "ResolveDbLibPath(Project, AltLib)" in setter
    assert "Link.DM_SetLibIdentifierKind(3);" in setter
    assert "Link.DM_SetLibraryIdentifier(FullDbLib + '/' + AltDbTable);" in setter
    assert "Link.DM_SetSourceLibraryName(ExtractFileName(FullDbLib));" in setter
    assert "Link.DM_SetDatabaseTableName(AltDbTable);" in setter
    assert "Link.DM_SetUseLibraryName(False);" in setter
    assert "Link.DM_SetUseDBTableName(False);" in setter
    assert "SplitTildes(SetParamsStr, SetItems);" in setter

    finder = _routine("FindVariationFor")
    assert "BaseComponentUniqueId(Comp.DM_UniqueId)" in finder

    param_setter = _routine("Proj_SetParameterVariation")
    assert param_setter.count("BaseComponentUniqueId(Comp.DM_UniqueId)") >= 2
