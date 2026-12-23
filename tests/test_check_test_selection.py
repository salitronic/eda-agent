# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""A large selection must reach pytest without overflowing the Windows command line."""
import subprocess
from pathlib import Path

import pytest


def test_long_selection_reaches_pytest_in_one_run(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    import check

    files = {tmp_path / f"test_{'a' * 76}_{i}.py" for i in range(400)}
    for path in files:
        path.touch()
    monkeypatch.setattr(check, "changed_files", lambda base: set())
    monkeypatch.setattr(check, "targeted_tests", lambda base, changed: files)
    monkeypatch.chdir(tmp_path)

    def preflight(args, cwd):
        assert len(subprocess.list2cmdline(args)) < 32767
        return subprocess.CompletedProcess(args, 0)

    def run_tests(args):
        assert Path.cwd() == root
        selected = {Path(arg) for arg in args if arg.endswith(".py")}
        assert selected == files | {check.TESTS / guard for guard in check.GUARDS}
        return pytest.ExitCode.TESTS_FAILED

    monkeypatch.setattr(subprocess, "run", preflight)
    monkeypatch.setattr(pytest, "main", run_tests)
    assert check.main([]) == pytest.ExitCode.TESTS_FAILED
    assert Path.cwd() == tmp_path
