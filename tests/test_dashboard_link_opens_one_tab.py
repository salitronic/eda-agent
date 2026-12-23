# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The status form's dashboard link opens one browser tab.

The button writes open_dashboard.url, and every server process (one per
MCP server of every Claude session) and the dashboard itself watch for
it. Each read it, then deleted it, so all those that saw it in the same
half second opened a tab: a dozen tabs for one click. The file is now
taken by a rename that only one process can win.
"""

from __future__ import annotations

import inspect
import multiprocessing
import os
import threading
import webbrowser
from types import SimpleNamespace

import pytest

from eda_agent import launch_guard, server, server_registry
from eda_agent.atomicfile import take_file_text
from eda_agent.bridge import altium_bridge as ab
from eda_agent.web import links


def _race(path: str, start, out) -> None:
    start.wait()
    out.put(take_file_text(path))


def test_of_many_processes_one_takes_the_link(tmp_path):
    link = tmp_path / "open_dashboard.url"
    link.write_text("http://127.0.0.1:8766/", encoding="utf-8")
    ctx = multiprocessing.get_context("spawn")
    start, out = ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=_race, args=(str(link), start, out))
             for _ in range(12)]
    for p in procs:
        p.start()
    start.set()
    got = [out.get(timeout=60) for _ in procs]
    for p in procs:
        p.join(timeout=60)
    assert [g for g in got if g is not None] == ["http://127.0.0.1:8766/"]
    assert list(tmp_path.iterdir()) == []


def test_a_missing_link_is_none(tmp_path):
    assert take_file_text(tmp_path / "open_dashboard.url") is None


def test_both_watchers_take_the_link():
    for fn in (ab.AltiumBridge._maybe_open_dashboard_sentinel, links.watch):
        src = inspect.getsource(fn)
        assert "take_file_text(sentinel)" in src, fn.__name__
        assert "sentinel.unlink()" not in src, fn.__name__


def test_a_click_opens_its_page_without_a_bridge_call(tmp_path, monkeypatch):
    opened, seen = [], threading.Event()

    def open_page(url):
        opened.append(url)
        seen.set()

    monkeypatch.setattr(webbrowser, "open", open_page)
    stop = links.start(tmp_path)
    try:
        link = tmp_path / "open_dashboard.url"
        link.write_text("https://example.org/sponsor", encoding="utf-8")
        assert seen.wait(20)
        assert opened == ["https://example.org/sponsor"] and not link.exists()
    finally:
        stop.set()


@pytest.mark.parametrize("backend, headless, watches", [
    ("altium", True, True), ("both", True, True),
    ("altium", False, False), ("kicad", True, False)])
def test_a_server_without_a_dashboard_watches_from_its_start(
        tmp_path, monkeypatch, backend, headless, watches):
    """With a dashboard, the dashboard is the watcher."""
    started = []

    class _Stopped(Exception):
        pass

    def no_exit(_code):
        raise _Stopped

    monkeypatch.setattr(server, "_install_stdio_guard", lambda: None)
    monkeypatch.setattr(launch_guard, "script_launcher", lambda: None)
    monkeypatch.setattr(server, "setup_logging", lambda: None)
    monkeypatch.setattr(server, "get_config", lambda: SimpleNamespace(
        workspace_dir=tmp_path, ensure_workspace=lambda: None))
    monkeypatch.setattr(server, "ACTIVE_BACKEND", backend)
    monkeypatch.setattr(server, "_dashboard_disabled_via_env", lambda: False)
    monkeypatch.setattr(server, "_run_stdio", lambda run: 0)
    monkeypatch.setattr(server.threading, "Thread", lambda **k: SimpleNamespace(
        start=lambda: None))
    monkeypatch.setattr(server_registry, "register", lambda ws: None)
    monkeypatch.setattr(server_registry, "unregister", lambda ws: None)
    monkeypatch.setattr(links, "start", started.append)
    monkeypatch.setattr(os, "_exit", no_exit)
    with pytest.raises(_Stopped):
        server.serve_mcp(no_dashboard=headless)
    assert started == ([tmp_path] if watches else [])
