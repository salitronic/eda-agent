# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Open the pages the status window in Altium asks for.

The window's Dashboard, Help and Sponsor buttons write the page's address
to open_dashboard.url in the workspace. The dashboard runs this watcher,
and a server without a dashboard starts it on its own, so the buttons work
before the first bridge call. The file is taken with take_file_text: of all
the processes watching it, one opens the page.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

POLL_SECONDS = 0.5


def watch(workspace_dir: Path, stop: threading.Event) -> None:
    """Open each page asked for until ``stop`` is set."""
    from ..atomicfile import take_file_text
    from .help import link_target

    sentinel = workspace_dir / "open_dashboard.url"
    while not stop.wait(POLL_SECONDS):
        if not sentinel.exists():
            continue
        url = take_file_text(sentinel)
        if url is None:
            continue
        url = link_target(url, workspace_dir)
        if url is None:
            continue
        try:
            import webbrowser
            webbrowser.open(url)
            logger.info("opened page asked for in Altium: %s", url)
        except Exception as e:  # noqa: BLE001 - the next click still works
            logger.debug("webbrowser.open failed: %s", e)


def start(workspace_dir: Path) -> threading.Event:
    """Run ``watch`` in the background; set the returned event to end it."""
    stop = threading.Event()
    threading.Thread(target=watch, args=(workspace_dir, stop),
                     name="status-window-links", daemon=True).start()
    return stop
