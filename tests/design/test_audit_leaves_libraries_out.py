# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The audit reads the project's sheets, not its symbol libraries.

The document list names a symbol library SCHLIB, which holds "SCH": it was
audited as a sheet, and its symbols, all drawn at the origin, were reported as
overlapping parts. Any project with a library in it failed.
"""
from __future__ import annotations

from eda_agent.design.audit import _list_sheets


class _Bridge:
    def __init__(self, docs):
        self.docs = docs

    def send_command(self, command, params=None, timeout=None):
        assert command == "project.get_documents"
        return self.docs


def test_a_symbol_library_is_not_a_sheet():
    docs = [{"file_path": "C:/p/One.SchDoc", "document_kind": "SCH"},
            {"file_path": "C:/p/Parts.SchLib", "document_kind": "SCHLIB"},
            {"file_path": "C:/p/NoKind.SchLib"},
            {"file_path": "C:/p/Board.PcbDoc", "document_kind": "PCB"},
            {"file_path": "C:/p/Feet.PcbLib", "document_kind": "PCBLIB"}]
    assert _list_sheets(_Bridge(docs), None) == ["C:/p/One.SchDoc"]
