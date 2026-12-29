# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Validator tests with a fake bridge, no Altium."""

from __future__ import annotations

from typing import Any

from eda_agent.design.validator import (
    Issue,
    ValidationReport,
    _classify_severity,
    validate,
)


class _FakeBridge:
    def __init__(
        self,
        messages: list[dict[str, Any]] | None = None,
        unconnected: list[dict[str, Any]] | None = None,
        fail_commands: set[str] | None = None,
        violations: list[dict[str, Any]] | None = None,
        focused: str = "",
    ) -> None:
        self.violations = violations or []
        self.focused = focused
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.messages = messages or []
        self.unconnected = unconnected or []
        self.fail_commands = fail_commands or set()

    def send_command(self, command: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((command, params or {}))
        if command in self.fail_commands:
            raise RuntimeError(f"forced failure on {command}")
        if command == "generic.run_erc":
            return {"violation_count": len(self.violations), "violations": self.violations}
        if command == "project.get_focused":
            return {"project_path": self.focused}
        if command == "project.get_messages":
            return {"messages": self.messages, "count": len(self.messages)}
        if command == "generic.get_unconnected_pins":
            return {
                "unconnected_pins": self.unconnected,
                "count": len(self.unconnected),
            }
        return {"ok": True}


def test_validator_clean_project_passes() -> None:
    bridge = _FakeBridge(messages=[], unconnected=[])
    report = validate(bridge=bridge)
    assert report.passed is True
    assert report.errors == []
    cmds = [c for c, _ in bridge.calls]
    assert "generic.run_erc" in cmds
    assert "generic.get_unconnected_pins" in cmds
    assert report.unread == []


def _violation(description: str, level: str, **more: Any) -> dict[str, Any]:
    """As Gen_GetErcViolations sends it."""
    return {"index": 0, "description": description, "detail": "", "level": level,
            "suppressed": False, "related_object_count": 1, "related_objects": [
                {"kind": "Net Label", "document": "main.SchDoc", "cross_probe": ""}], **more}


def test_an_erc_error_fails_the_report() -> None:
    """It came through project.get_messages, which sends no severity, and
    was filed as information: a design with a short passed."""
    for level in ("error", "fatal", ""):
        report = validate(bridge=_FakeBridge(violations=[_violation("Short: VCC and GND", level)]))
        assert report.passed is False
        assert [e.category for e in report.errors] == ["erc"]
        assert report.errors[0].text == "Short: VCC and GND"
        assert report.errors[0].sheet == "main.SchDoc"


def test_warnings_and_suppressed_violations_do_not_fail_it() -> None:
    report = validate(bridge=_FakeBridge(violations=[
        _violation("Net has only one pin", "warning"),
        _violation("Duplicate nets", "error", suppressed=True),
        _violation("Off grid", "no_report")]))
    assert report.passed is True
    assert [w.text for w in report.warnings] == ["Net has only one pin"]


def test_a_read_that_failed_is_not_a_pass() -> None:
    for command, name in (("generic.run_erc", "erc"),
                          ("generic.get_unconnected_pins", "unconnected_pins")):
        report = validate(bridge=_FakeBridge(fail_commands={command}))
        assert report.passed is False and report.errors == []
        assert report.unread == [name]


def test_every_read_is_of_the_project_that_was_named() -> None:
    bridge = _FakeBridge(focused="C:\\a\\Mine.PrjPcb")
    assert validate("c:/a/mine.PrjPcb", bridge=bridge).passed is True
    assert dict(bridge.calls)["generic.get_unconnected_pins"] == {"project_path": "c:/a/mine.PrjPcb"}

    other = _FakeBridge(focused="C:\\b\\Other.PrjPcb")
    report = validate("C:\\a\\Mine.PrjPcb", bridge=other)
    assert report.passed is False and report.unread == ["erc"]
    assert "Other.PrjPcb" in report.notes[0]
    assert "generic.run_erc" not in [c for c, _ in other.calls]


def test_validator_unconnected_pins_become_errors() -> None:
    bridge = _FakeBridge(
        unconnected=[
            {
                "designator": "U1",
                "pin_number": "5",
                "pin_name": "VOUT",
                "sheet": "main.SchDoc",
            },
            {
                "designator": "R3",
                "pin_number": "1",
                "pin_name": "1",
                "sheet": "main.SchDoc",
            },
        ]
    )
    report = validate(bridge=bridge)
    assert report.passed is False
    pins = [e for e in report.errors if e.category == "unconnected_pin"]
    assert len(pins) == 2
    assert {e.refdes for e in pins} == {"U1", "R3"}


def test_validator_skip_erc_skips_run_erc() -> None:
    bridge = _FakeBridge()
    validate(bridge=bridge, skip_erc=True)
    cmds = [c for c, _ in bridge.calls]
    assert "generic.run_erc" not in cmds
    assert "project.get_messages" in cmds


def test_validator_handles_get_messages_failure() -> None:
    bridge = _FakeBridge(fail_commands={"project.get_messages"})
    report = validate(bridge=bridge, skip_erc=True)
    assert report.passed is False and report.unread == ["messages"]
    assert any("get_messages failed" in n for n in report.notes)
    # Should still try the unconnected-pins query
    cmds = [c for c, _ in bridge.calls]
    assert "generic.get_unconnected_pins" in cmds


def test_validator_serializes_to_dict() -> None:
    bridge = _FakeBridge(
        messages=[
            {
                "message": "[ERC Error] Floating",
                "severity": "Error",
                "source": "main.SchDoc",
            }
        ]
    )
    report = validate(bridge=bridge, skip_erc=True)
    blob = report.to_dict()
    assert blob["passed"] is False
    assert blob["errors"][0]["text"] == "[ERC Error] Floating"
    assert isinstance(blob["warnings"], list)


def test_classify_severity() -> None:
    assert _classify_severity("Error") == "error"
    assert _classify_severity("FATAL") == "error"
    assert _classify_severity("Warning") == "warning"
    assert _classify_severity("info") == "info"
    assert _classify_severity(None) == "info"
    assert _classify_severity("anything else") == "info"


def test_validator_passes_project_path_through() -> None:
    bridge = _FakeBridge()
    validate("C:\\proj.PrjPcb", bridge=bridge)
    msg_calls = [params for cmd, params in bridge.calls if cmd == "project.get_messages"]
    assert msg_calls and msg_calls[0]["project_path"] == "C:\\proj.PrjPcb"
