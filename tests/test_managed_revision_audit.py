# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
# Copyright (c) 2026 Meet Bhatt
"""Mixed Workspace revisions must be diagnosed without relinking any part."""
import asyncio

import pytest

from eda_agent.tools import audit


def part(revision="REV-A", **changes):
    return {"Designator.Text": "U1", "VaultGUID": "VAULT-A", "ItemGUID": "ITEM-A",
            "RevisionGUID": revision, "DesignItemId": "CMP-1-1", "CurrentPartID": "1",
            "_doc": "power.SchDoc", **changes}


def read(*rows, **extra):
    return {"objects": list(rows), "count": len(rows), "sheets_processed": 2,
            "properties": {"unknown": [], "failed": [], "unreadable": []}, **extra}


def test_mixed_revisions_across_sheets_keep_part_identities():
    rows = [part(), part("REV-B", **{"CurrentPartID": "2", "_doc": "control.SchDoc",
                                    "DesignItemId": "CMP-1-2"})]
    result = audit._managed_revision_mismatches(read(*rows))
    assert result["violations"] == 1
    assert result["checked"] == 2
    assert result["complete"]
    assert [(p["sheet"], p["part_id"], p["design_item_id"], p["revision_guid"])
            for p in result["items"][0]["parts"]] == [
                ("power.SchDoc", "1", "CMP-1-1", "REV-A"),
                ("control.SchDoc", "2", "CMP-1-2", "REV-B")]


@pytest.mark.parametrize("other", [
    part("rev-a", **{"Designator.Text": "u1", "VaultGUID": "vault-a", "ItemGUID": "item-a"}),
    part("REV-B", ItemGUID="ITEM-B"),
    part("REV-B", VaultGUID="VAULT-B"),
    part("REV-B", **{"Designator.Text": "U2"}),
    part("", VaultGUID="", ItemGUID=""),
])
def test_equal_revisions_or_different_identities_are_not_mismatches(other):
    assert audit._managed_revision_mismatches(read(part(), other))["violations"] == 0


def test_identity_grouping_is_case_insensitive():
    result = audit._managed_revision_mismatches(read(part(), part("REV-B", **{
        "Designator.Text": "u1", "VaultGUID": "vault-a", "ItemGUID": "item-a"})))
    assert result["violations"] == 1


@pytest.mark.parametrize("row", [part(""), part(ItemGUID=""),
                                     part(**{"Designator.Text": "U?"}), {}, None])
def test_incomplete_and_unannotated_parts_are_not_reported_as_clean(row):
    result = audit._managed_revision_mismatches(read(part(), row))
    assert result["violations"] == 0
    assert result["unchecked"] == 1
    assert not result["complete"]


@pytest.mark.parametrize("extra", [
    {"sheets_skipped": 1, "sheets_warning": "Load the remaining sheet"},
    {"properties": {"failed": ["RevisionGUID"]}},
    {"properties": {"unreadable": ["ItemGUID"]}},
    {"properties": {"unknown": ["VaultGUID"]}},
])
def test_partial_reads_preserve_findings_and_diagnostics(extra):
    result = audit._managed_revision_mismatches(read(part(), part("REV-B"), **extra))
    assert result["violations"] == 1
    assert not result["complete"]
    for key, value in extra.items():
        assert result["source"][key] == value


def test_failed_read_does_not_claim_zero_violations():
    result = audit._managed_revision_mismatches({"error": "NO_PROJECT"})
    assert not result["ok"]
    assert "violations" not in result


def tool(monkeypatch, reply):
    calls = []
    original = {"checked": 2, "violations": 1, "items": [{"designator": "U1", "count": 2}]}

    class Bridge:
        async def send_command_async(self, command, params, **kwargs):
            calls.append((command, params))
            if command == "audit.find_designator_collisions":
                return original
            if isinstance(reply, Exception):
                raise reply
            return reply

    tools = {}

    class MCP:
        def tool(self):
            def register(fn):
                tools[fn.__name__] = fn
                return fn
            return register

    monkeypatch.setattr(audit, "get_bridge", Bridge)
    audit.register_audit_tools(MCP())
    return tools["audit_find_designator_collisions"], calls, original


def test_default_does_not_add_a_project_read(monkeypatch):
    fn, calls, original = tool(monkeypatch, read())
    assert asyncio.run(fn()) == original
    assert calls == [("audit.find_designator_collisions", {})]


def test_opt_in_reads_source_identities_without_mutating(monkeypatch):
    fn, calls, original = tool(monkeypatch, read(part(), part("REV-B")))
    result = asyncio.run(fn(include_managed_revisions=True))
    assert result["managed_revisions"]["violations"] == 1
    assert {k: result[k] for k in original} == original
    assert len(calls) == 2
    command, args = calls[1]
    assert command == "generic.query_objects"
    assert args["scope"] == "project"
    assert args["object_type"] == "eSchComponent"
    assert args["limit"] == "0"
    assert {"VaultGUID", "ItemGUID", "RevisionGUID", "CurrentPartID", "Designator.Text"} <= set(args["properties"].split(","))


def test_read_timeout_preserves_collision_result(monkeypatch):
    fn, calls, original = tool(monkeypatch, TimeoutError("identity read timed out"))
    result = asyncio.run(fn(include_managed_revisions=True))
    assert {k: result[k] for k in original} == original
    assert result["managed_revisions"] == {"ok": False, "reason": "identity read timed out"}


def test_zero_loaded_sheets_is_not_a_complete_check():
    result = audit._managed_revision_mismatches(read(sheets_processed=0))
    assert not result["complete"]


def test_folded_audit_exposes_the_option(monkeypatch):
    from mcp.server.fastmcp import FastMCP
    from eda_agent.tools.folds import FoldingServer

    calls = []

    class Bridge:
        async def send_command_async(self, command, params, **kwargs):
            calls.append(command)
            if command == "generic.query_objects":
                return read(part(), part("REV-B"))
            return {"checked": 2, "violations": 1, "items": []}

    monkeypatch.setattr(audit, "get_bridge", Bridge)
    server = FoldingServer(FastMCP("test"))
    audit.register_audit_tools(server)
    server.finish()
    result = asyncio.run(server.call_tool("audit", {
        "kind": "designator_collisions", "args": {"include_managed_revisions": True}}))
    assert "generic.query_objects" in calls
    assert "managed_revisions" in str(result)
