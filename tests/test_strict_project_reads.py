# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Strict schematic reads must not turn a single loaded sheet into a project."""
import asyncio

import pytest

from eda_agent.bridge.exceptions import AltiumCommandError
from eda_agent.tools import generic
from tests.test_metric_grid_coordinates import _tools


@pytest.fixture(params=["obj_query", "obj_count"])
def read(request, monkeypatch):
    tools, sent = _tools(monkeypatch)
    args = {"object_type": "eNetLabel", "scope": "project", "require_all_sheets": True}
    if request.param == "obj_query":
        args["properties"] = "Text"

    def run(reply, docs=None, **options):
        class Bridge:
            async def send_command_async(self, command, params):
                sent.append((command, params))
                if command == "project.get_documents":
                    if isinstance(docs, Exception):
                        raise docs
                    return docs
                assert command in ("generic.query_objects", "generic.get_object_count")
                return reply

        monkeypatch.setattr(generic, "get_bridge", Bridge)
        return asyncio.run(tools[request.param](**{**args, **options})), sent

    return run


def test_skipped_sheets_withhold_even_nonempty_results(read):
    out, sent = read({"objects": [{"Text": "GND"}], "count": 1, "sheets_processed": 1,
                      "sheets_seen": 17, "sheets_skipped": 16})
    assert len(sent) == 1 and "require_all_sheets" not in sent[0][1]
    assert out["success"] is False and out["error"] == "INCOMPLETE_PROJECT_READ"
    assert out["sheet_coverage"] == "partial" and out["sheets_skipped"] == 16
    assert "proj_load_sheets" in out["reason"]
    assert "objects" not in out and "count" not in out


def test_default_preserves_partial_response_and_one_call(read):
    reply = {"count": 1, "sheets_processed": 1, "sheets_seen": 17,
             "sheets_skipped": 16, "sheets_warning": "Not loaded"}
    out, sent = read(reply.copy(), require_all_sheets=False)
    assert len(sent) == 1 and "require_all_sheets" not in sent[0][1]
    assert all(out[k] == v for k, v in reply.items())
    assert "sheet_coverage" not in out


def test_success_without_warning_checks_same_project_schematics_only(read):
    path = "D:/Demo/Board.PrjPcb"
    docs = [{"document_kind": kind} for kind in ("SCH", "PCB", "SCH")]
    out, sent = read({"sheets_processed": 2, "count": 0, "objects": []},
                     docs=docs, scope=path)
    assert sent[0][1]["scope"] == {"type": "project", "file_path": path}
    assert sent[1:] == [("project.get_documents", {"project_path": path})]
    assert out["sheet_coverage"] == "complete" and out["sheets_seen"] == 2
    assert out["sheets_skipped"] == out["count"] == 0


def test_complete_counters_need_no_second_call(read):
    out, sent = read({"sheets_processed": 17, "sheets_seen": 17, "sheets_skipped": 0,
                      "objects": [{"Text": "GND"}], "count": 1})
    assert len(sent) == 1 and out["sheet_coverage"] == "complete" and out["count"] == 1


def test_unreported_missing_sheets_are_caught(read):
    out, sent = read({"count": 4, "sheets_processed": 1},
                     docs={"result": [{"document_kind": "SCH"}] * 17})
    assert sent[1:] == [("project.get_documents", {})]
    assert out["sheet_coverage"] == "partial" and out["sheets_skipped"] == 16
    assert "count" not in out


@pytest.mark.parametrize("counters,docs", [
    ({}, None),
    ({"sheets_processed": 0}, []),
    ({"sheets_processed": 1}, [{"document_kind": "SCH"}, {}]),
    ({"sheets_processed": 1}, [{"document_kind": "SCH"}, {"document_kind": 1}]),
    ({"sheets_processed": 1}, AltiumCommandError("Cannot list project sheets")),
    ({"sheets_processed": 1, "sheets_seen": 17, "sheets_skipped": 0}, None),
    ({"sheets_processed": True, "sheets_seen": 1, "sheets_skipped": 0}, None),
])
def test_unverified_coverage_withholds_results(read, counters, docs):
    out, _ = read({"count": 0, "objects": [], **counters}, docs=docs)
    assert out["error"] == "SHEET_COVERAGE_UNKNOWN" and out["sheet_coverage"] == "unknown"
    assert "count" not in out and "objects" not in out


def test_preserve_bridge_refusal(read):
    reply = {"success": False, "error": {"code": "REFUSED_BY_POLICY"}}
    out, sent = read(reply.copy())
    assert out == reply and len(sent) == 1


def test_strict_mode_requires_project_scope(read):
    out, sent = read({}, scope="active_doc")
    assert out["error"] == "INVALID_SHEET_SCOPE" and sent == []


def test_strict_query_disallows_early_stop(monkeypatch):
    tools, sent = _tools(monkeypatch)
    out = asyncio.run(tools["obj_query"]("eNetLabel", "Text", scope="project",
                                          limit=1, require_all_sheets=True))
    assert out["error"] == "INVALID_SHEET_SCOPE" and sent == []
