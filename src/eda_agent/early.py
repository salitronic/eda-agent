# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The client's initialize request, answered before the MCP library loads.

An MCP client gives a server about 30 seconds to answer its initialize
request. Loading the MCP library alone took 15 to 35 seconds on a busy
machine, so a server that answered only once it had loaded failed to
connect. A server started to serve reads the request first, answers it
from here (standard library only), and passes the session a copy of it
under an id of its own, whose answer is dropped (``answer``, ``drops``).
The session then runs as if it had answered the client itself.

The client asks for the tool, prompt and resource lists next, with the
same limit, and the tools took longer than that to register. A thread
relays the client's messages to the session and answers those four lists
from the ones the last server wrote once its tools were registered
(``relay``, ``save_lists``), while they are still the lists this server
will have: same eda-agent version, source files, settings and Python. A
server that registers different ones tells the client the list changed.

The answers are the ones the MCP session gives: tests hold them equal.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
from pathlib import Path
from typing import BinaryIO, Optional

from .atomicfile import replace_with_retry

#: The protocol versions the MCP library accepts; a test holds this to it.
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]

#: What the server offers, as FastMCP declares it; a test holds this to it.
CAPABILITIES = {
    "experimental": {},
    "prompts": {"listChanged": False},
    "resources": {"subscribe": False, "listChanged": False},
    "tools": {"listChanged": True},
}

#: The requests answered from the saved lists.
LISTS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")

#: Held for every line written to the client, so the relay's answers and
#: the session's never interleave.
WRITE_LOCK = threading.Lock()

#: The id the session's copy of the request carries.
REPLAY_ID = "eda-agent-early-initialize"


class _Early:
    stdin: Optional[BinaryIO] = None
    #: The client's own request, as read.
    client_line: Optional[bytes] = None
    #: What the session reads before the rest of stdin.
    first: Optional[bytes] = None
    out: Optional[BinaryIO] = None
    #: The saved lists and what they were saved for (relay).
    lists_path: Optional[Path] = None
    lists_key: tuple = ()

    def __init__(self) -> None:
        #: The lists given to the client from the saved ones, by method.
        self.served: dict = {}


state = _Early()


def initialize_result(params: dict, name: str, version: str, instructions: str) -> dict:
    """The result of an initialize request with ``params``."""
    asked = (params or {}).get("protocolVersion")
    result = {
        "protocolVersion": asked if asked in SUPPORTED_PROTOCOL_VERSIONS
        else LATEST_PROTOCOL_VERSION,
        "capabilities": json.loads(json.dumps(CAPABILITIES)),
        "serverInfo": {"name": name, "version": version},
    }
    if instructions:
        result["instructions"] = instructions
    return result


def answer(stdin: BinaryIO, stdout: BinaryIO, *, name: str, version: str,
           instructions: str) -> None:
    """Read the client's first message from ``stdin``; answer it on
    ``stdout`` when it is initialize. What the session must read first is
    then in ``state.first``."""
    line = stdin.readline()
    state.stdin = stdin
    state.first = line or None
    try:
        message = json.loads(line) if line.strip() else None
    except (ValueError, UnicodeDecodeError):
        message = None
    if not (isinstance(message, dict) and message.get("method") == "initialize"
            and "id" in message):
        return
    reply = {"jsonrpc": "2.0", "id": message["id"],
             "result": initialize_result(message.get("params") or {},
                                         name, version, instructions)}
    write_line(stdout, json.dumps(reply).encode("utf-8") + b"\n")
    state.out = stdout
    state.client_line = line
    replay = dict(message)
    replay["id"] = REPLAY_ID
    state.first = json.dumps(replay).encode("utf-8") + b"\n"


def answered() -> bool:
    return state.client_line is not None


def drops(line: str) -> bool:
    """Whether ``line`` is the session's answer to the copied request,
    which the client never asked for and must not see."""
    if not answered() or REPLAY_ID not in line:
        return False
    try:
        message = json.loads(line)
    except ValueError:
        return False
    return isinstance(message, dict) and message.get("id") == REPLAY_ID \
        and "method" not in message


def should_answer(argv: list[str]) -> bool:
    """Whether to answer here: serving on a pipe, and not about to start
    the server again for a --backend or --toolset flag (the new server
    reads the request itself)."""
    if any(a in ("--backend", "--toolset") or a.startswith(("--backend=", "--toolset="))
           for a in argv[1:]):
        return False
    try:
        return not sys.stdin.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def write_line(out: BinaryIO, line: bytes) -> None:
    with WRITE_LOCK:
        out.write(line)
        out.flush()


def lists_key(version: str, backend: str, toolset: str) -> str:
    """What the lists depend on: eda-agent's version and source files,
    the backend, toolset and other eda-agent settings, and Python."""
    digest = hashlib.sha256()
    settings = sorted((k, v) for k, v in os.environ.items()
                      if k.startswith("EDA_AGENT_") and k != "EDA_AGENT_RELOAD")
    digest.update(json.dumps([version, backend, toolset, settings, sys.version]).encode())
    root = Path(__file__).resolve().parent
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(files):
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                digest.update(f"{os.path.relpath(path, root)}|{st.st_mtime_ns}|{st.st_size}\n".encode())
    return digest.hexdigest()


def _saved_lists(path: Optional[Path], key: str) -> dict:
    if path is None or not key:
        return {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict) or saved.get("key") != key:
        return {}
    results = saved.get("results")
    return results if isinstance(results, dict) else {}


def save_lists(path: Path, key: str, results: dict) -> None:
    """Keep this server's lists for the next one to answer with."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps({"key": key, "results": results}), encoding="utf-8")
        # Refused on Windows while another server reads the file; that
        # server keeps the same lists, so this one's are not needed.
        replace_with_retry(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _answer_from_lists(line: bytes) -> bool:
    try:
        message = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return False
    if not (isinstance(message, dict) and message.get("method") in LISTS
            and "id" in message):
        return False
    if (message.get("params") or {}).get("cursor"):
        return False
    # Checked at each request: a source change while the proxy serves
    # (devproxy.py) makes the saved lists stale.
    key = lists_key(*state.lists_key) if state.lists_key else ""
    result = _saved_lists(state.lists_path, key).get(message["method"])
    if not isinstance(result, dict):
        return False
    state.served[message["method"]] = result
    write_line(state.out, json.dumps(
        {"jsonrpc": "2.0", "id": message["id"], "result": result}).encode("utf-8") + b"\n")
    return True


def relay(client_in: BinaryIO, client_out: BinaryIO, *,
          lists_path: Optional[Path], key_parts: tuple) -> BinaryIO:
    """Pass the client's messages on through a pipe, answering the list
    requests from the saved lists; returns the pipe the session reads.
    Call after ``answer``."""
    state.out = client_out
    state.lists_path = lists_path
    state.lists_key = key_parts
    read_fd, write_fd = os.pipe()
    first = state.first

    def pump() -> None:
        try:
            if first:
                os.write(write_fd, first)
            for line in iter(client_in.readline, b""):
                try:
                    if _answer_from_lists(line):
                        continue
                except Exception:  # noqa: BLE001 - the session answers instead
                    pass
                view = memoryview(line)
                while view:
                    view = view[os.write(write_fd, view):]
        except OSError:
            pass
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass

    threading.Thread(target=pump, name="client-relay", daemon=True).start()
    state.first = None
    state.stdin = os.fdopen(read_fd, "rb")
    return state.stdin
