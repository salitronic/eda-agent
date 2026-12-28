# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Regression cases for old log prefixes and phase timing extensions."""
import json
import sys
from pathlib import Path

from eda_agent.diag.performance import report, summarize
from eda_agent.web.dashboard import _parse_line

STAMP = "2026-01-01 10:00:00.000"
HERE = Path(__file__).resolve().parents[1]


def _line(ms, reply, command="pcb.test", tag="OK"):
    return f"{STAMP},{ms},{command},{tag},234,{reply}\n"


def test_actual_failure_even_with_ok_tag_and_truncation():
    bad = '{"id":"job-X","success":false,"error":{"code":"BAD_SECTION","message":"secret, path'
    good = '{"id":"job-Y","success":true,"data":{"success":false}}'
    result = summarize([
        f"\ufeff{STAMP},0,_session_start,version=2026.12.18.1,protocol=2",
        _line(9, bad), _line(15, good),
        _line(3, '{"id":"other","data":{"id":"job-other"}}'),
        _line(1, '{"data":{"id":"job-nested"}}'),
        f"{STAMP},0,_session_end,requests=3", "", "torn line",
    ], "job-")
    assert result["count"] == 2 and result["total_ms"] == 24 and result["errors"] == 1
    assert result["script_versions"] == {"2026.12.18.1": 2}
    row, = result["commands"]
    assert row["error_codes"] == {"BAD_SECTION": 1}
    assert row["median_ms"] == 12 and row["response_chars"] == 468
    assert row["phases"] == {}
    assert "secret" not in json.dumps(result) and "job-X" not in json.dumps(result)
    assert _parse_line(_line(9, bad)).severity() == "error"
    assert _parse_line(_line(9, good)).severity() == "ok"


def test_pascal_phases_and_legacy_samples_stay_separate():
    reply = '{"id":"abcd2345","success":true,"data":{"section":"pads","pads":['
    new = _line(17, reply + "\tphase_ms=2/10/4", "pcb.get_layout_model")
    old = _line(8, reply, "pcb.get_layout_model")
    result = summarize([_line(0, "", tag="EXCEPTION"), new, old])
    assert result["errors"] == 1
    first = result["commands"][0]
    assert first["sections"]["pads"]["count"] == 2
    assert first["total_ms"] == 25
    assert {k: v["total_ms"] for k, v in first["phases"].items()} == {
        "setup_ms": 2, "handler_ms": 10, "write_ms": 4, "other_ms": 1}
    assert first["phases"]["write_ms"]["count"] == 1
    assert _parse_line(new).payload_prefix == _parse_line(old).payload_prefix == reply
    assert _parse_line(new).request_id == "abcd2345"
    pas = (HERE / "scripts/altium/StatusForm.pas").read_text(encoding="utf-8")
    assert "#9 + 'phase_ms=' + IntToStr(SetupMs) + '/' + IntToStr(HandlerMs)" in pas
    assert "+ '/' + IntToStr(WriteMs)" in pas


def test_inconsistent_ticks_and_truncated_measurements():
    row, = summarize([
        _line(9, '{"solve_ms":5,"apply_ms":-1}\tphase_ms=4/8/5', "pcb.compute_impedance"),
        _line(9, '{"solve_ms":2', "pcb.compute_impedance"),
        _line(9, '{"solve_ms":3,"apply_ms":0}', "pcb.compute_impedance"),
    ])["commands"]
    assert set(row["phases"]) == {"solve_ms", "apply_ms"}
    assert row["phases"]["solve_ms"]["total_ms"] == 8
    assert row["phases"]["apply_ms"]["count"] == 1


def test_percentiles_are_nearest_rank_and_output_is_stable():
    row, = summarize(_line(i, "{}") for i in range(20, 0, -1))["commands"]
    assert row["median_ms"] == 10.5 and row["p95_ms"] == 19 and row["max_ms"] == 20
    assert summarize([])["commands"] == []


def test_cli_read_only_log(tmp_path, capsys, monkeypatch):
    from eda_agent import server
    log = tmp_path / "activity.log"
    raw = _line(31, '{"id":"job-1","success":true}').encode()
    log.write_bytes(raw)
    monkeypatch.setattr(sys, "argv", ["eda-agent", "perf", "--log", str(log),
                                    "--prefix", "job-", "--json"])
    assert server.main() == 0
    assert json.loads(capsys.readouterr().out)["total_ms"] == 31
    assert report(log, "", False) == 0
    assert "pcb.test" in capsys.readouterr().out
    assert report(tmp_path / "absent", "", False) == 1
    assert log.read_bytes() == raw
