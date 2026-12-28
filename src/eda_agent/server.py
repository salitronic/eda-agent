# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""EDA Agent MCP Server - Main entry point + CLI subcommands."""

import argparse
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

# Run as ``python -m eda_agent.server`` this module is ``__main__``; a later
# ``import eda_agent.server`` (the dashboard does one) would otherwise load
# it a second time, a second server with its own tools.
if __name__ == "__main__":
    sys.modules.setdefault("eda_agent.server", sys.modules[__name__])

from .surface import BACKENDS, DEFAULT_BACKEND, DEFAULT_TOOLSET, TOOLSETS
from .config import get_config


def register_backend(mcp, backend: str = DEFAULT_BACKEND,
                     toolset: str = DEFAULT_TOOLSET) -> str:
    """Register one backend's tools on ``mcp`` (tools.register_backend).

    The tools package is imported here and not at the top of this module:
    it imports every tool module, seconds of work a server started to
    serve does after it has answered the client (see _register_tools).
    """
    from .tools import register_backend as register
    return register(mcp, backend, toolset)

logger = logging.getLogger("eda_agent")


class _ThreadAwareStdout:
    """sys.stdout wrapper that keeps the MAIN thread's writes on the
    real stdout (which the MCP server uses for JSON-RPC) but redirects
    every BACKGROUND-thread write to stderr.

    Lenient MCP clients (Claude Code) tolerate stray stdout bytes from
    the dashboard thread; strict clients (Codex) see a single non-JSON
    byte and close the transport. This wrapper makes the dashboard
    coexist with strict-stdio clients without disabling it -- any
    background-thread print() / write() lands on stderr where it's
    safe, while the main thread's MCP I/O stays untouched.
    """

    __slots__ = ("_real_stdout", "_real_stderr")

    def __init__(self, real_stdout, real_stderr):
        self._real_stdout = real_stdout
        self._real_stderr = real_stderr

    def _target(self):
        if threading.current_thread() is threading.main_thread():
            return self._real_stdout
        return self._real_stderr

    # Required stream methods. Delegating __getattr__ alone isn't safe
    # because some callers do isinstance checks / direct attribute peeks
    # before writing.
    def write(self, s):
        return self._target().write(s)

    def writelines(self, lines):
        return self._target().writelines(lines)

    def flush(self):
        return self._target().flush()

    def isatty(self):
        return self._target().isatty()

    def fileno(self):
        return self._target().fileno()

    @property
    def buffer(self):
        return self._target().buffer

    @property
    def encoding(self):
        return self._target().encoding

    @property
    def errors(self):
        return self._target().errors

    def __getattr__(self, name):
        return getattr(self._target(), name)


def _install_stdio_guard() -> None:
    """Replace sys.stdout with the thread-aware wrapper.

    Idempotent: a second call is a no-op. Captures the original stdout
    so the MCP main thread can keep writing JSON-RPC to it; everything
    on background threads falls through to stderr automatically.
    """
    if isinstance(sys.stdout, _ThreadAwareStdout):
        return
    sys.stdout = _ThreadAwareStdout(sys.stdout, sys.stderr)


def setup_logging() -> None:
    """Configure logging for the MCP server."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    )
    root = logging.getLogger("eda_agent")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    # A capped file in the workspace beside stderr, and secrets redacted
    # from both. Best-effort: a workspace that cannot be written never
    # stops the server.
    try:
        from .config import get_config
        from .server_log import install

        install(root, get_config().workspace_dir)
    except Exception:  # noqa: BLE001
        pass


# Which EDA tool this server drives. Resolved once, at import, from the
# environment so it is settled before the dashboard (which reads the
# registered tool set) or any subcommand touches ``mcp``. MCP clients select
# it in their server config's ``env``; the ``--backend`` CLI flag re-execs
# with this set for terminal use. Altium is the default so existing installs
# are unaffected.
ACTIVE_BACKEND = os.environ.get("EDA_AGENT_BACKEND", DEFAULT_BACKEND)
# Normalised here as registration does, since the server is named for it
# before its tools are registered.
ACTIVE_BACKEND = (ACTIVE_BACKEND or DEFAULT_BACKEND).strip().lower()
if ACTIVE_BACKEND not in BACKENDS:
    ACTIVE_BACKEND = DEFAULT_BACKEND

# Some MCP clients cap tool count or stall serializing hundreds of schemas
# at startup. EDA_AGENT_TOOLSET=minimal advertises only tool_catalog and
# tool_invoke while keeping every other tool reachable through them. The
# default stays "full" so existing installs are unaffected.
ACTIVE_TOOLSET = os.environ.get("EDA_AGENT_TOOLSET", DEFAULT_TOOLSET)

# WHY THERE ARE SERVER INSTRUCTIONS AT ALL.
#
# tool_catalog and tool_guide only help a caller who thinks to call them,
# and the recorded failures are precisely the ones where nobody did: a
# capability was reported ABSENT while the tool existed under another
# namespace, four times over. A tool description cannot fix that, because
# it is read only once the right tool has already been found. Server
# instructions are the one piece of text a client sees before choosing
# anything, so the pointer belongs here.
#
# Deliberately short. This is prepended to a client's context on every
# session, so it earns its place by covering the mistakes that actually
# happened and nothing else.
#
# And short enough to arrive whole: Claude Code passes on only the first
# CLIENT_INSTRUCTIONS_LIMIT characters. At 4,683 the preamble lost its
# end there, mid-word in the length rule, so the sentence saying a plain
# length is in the session's unit "whatever its description says" never
# reached a client reading descriptions that say mils (#448).
CLIENT_INSTRUCTIONS_LIMIT = 4096

# Altium only: it is the backend with tools that drive the interface. The
# week of 2026-09-19 produced three separate sessions that fell back to
# them after an API tool seemed to fail or be missing. Placement ended in
# the Place Part dialog and a crashed Altium, a text-frame delete in an
# interactive process waiting for a mouse drag, and a Design Item ID change
# in a plan to edit 1,499 symbols through the Properties panel. The API
# route existed for two of the three; the third was a real gap, now fixed.
# "Usually" is the accurate word, and a genuine gap is worth reporting.
# The paragraph then told sessions to ask the user before driving the
# interface, and they did: they asked George to click things they could
# click themselves. His rule (2026-10-23): the API route when there is
# one, otherwise the interface, without asking.
_UI_AUTOMATION_ALTIUM = (
    "API tools first, then the interface. The app_ tools that press\n"
    "buttons, pick menus and type into dialogs (app_menu, app_ui,\n"
    "app_drive_dialogs ...) come second. An API tool that seemed to fail\n"
    "or be missing has usually had a wrong argument or was not found, and\n"
    "driving a dialog instead has crashed Altium: first {reach} with\n"
    "what you are trying to do. When there is no API route,\n"
    "drive the interface yourself: never ask the user to click, pick a\n"
    "menu or press a button you can press. Answer every dialog you raise\n"
    "(app_screenshot, app_list_open_dialogs) as the task requires;\n"
    "needs_a_human marks one the driver will not answer blindly, not one\n"
    "for the user. Ask the user only for decisions. Say which step needed\n"
    "the interface: a missing API route gets fixed.\n"
    "\n"
)

_UI_AUTOMATION_PARAGRAPHS = {
    "altium": _UI_AUTOMATION_ALTIUM,
    "both": _UI_AUTOMATION_ALTIUM,
    "easyeda": "",
    "kicad": "",
}


#: The length rule, the same on every backend (lengths.py).
_UNITS = (
    "Lengths: each session works in one unit, mil or mm\n"
    "(length_units reads or sets it; mil unless set otherwise). A length\n"
    "whose name has no unit (x, width, hole_size) is in the session's\n"
    "unit, in arguments and replies, even where its description says\n"
    "mils. A name with a unit means it: thickness_mils is mils,\n"
    "thickness_mm may replace it, and replies rename such keys to the\n"
    "session's unit and say length_units. length_units beside a call's\n"
    "arguments sets the unit for that call alone.\n"
)

def build_server_instructions(
    toolset: str = DEFAULT_TOOLSET, backend: str = DEFAULT_BACKEND
) -> str:
    """The preamble, worded for the surface the client will actually see.

    Under the minimal toolset only tool_catalog and tool_invoke are
    advertised, so instructing a client to "call tool_guide" names
    something it cannot see. It stays reachable through tool_invoke, and
    saying which applies is the difference between guidance and a dead
    end for the clients that most need the guidance.

    What applies to one kind of document is not here: tool_guide gives
    it for a document_kind (briefings.py), and the line pointing there is
    left out for a backend that has no briefing.
    """
    from .briefings import KINDS, briefing
    if (toolset or DEFAULT_TOOLSET).strip().lower() == "minimal":
        reach = 'reach tool_guide through tool_invoke'
    else:
        reach = "call tool_guide"
    kinds = [k for k in KINDS if briefing(k, backend or DEFAULT_BACKEND)]
    briefed = (f"Before working on a document, {reach} with its\n"
               f"document_kind and no task ({', '.join(kinds)}):\n"
               "it gives what to know for that kind first.\n\n") if kinds else ""
    ui = _UI_AUTOMATION_PARAGRAPHS.get(
        (backend or DEFAULT_BACKEND).strip().lower(), _UI_AUTOMATION_ALTIUM)
    ui = ui.replace("{reach}", reach)
    altium = (backend or DEFAULT_BACKEND).strip().lower() in ("altium", "both")
    items = (
        "One call for many: nearly every tool takes items, a list of its own\n"
        "arguments, one dict per item; arguments beside it apply to all.\n"
        "Twenty arcs or ten pin renames are one call"
        + (" and one undo step in Altium\n"
           "(up to 200 items a request). The reply gives each item's result\n"
           "in order and which failed; items before a failure stay applied.\n"
           "A plural tool (pcb_place_arcs) takes its list directly.\n"
           if altium else
           ", not twenty. The reply lists\n"
           "each item's result in order.\n")
        + "A single call works as it always has.\n"
        "\n"
        "Call these tools through this connection.\n"
        "A script that starts eda-agent as its own MCP server is refused;\n"
        "many objects go in one call's items.\n"
        "\n")
    return (
        "Tools are grouped by the document they act on, and mixing them up\n"
        "is the most common error: lib_ acts on a .PcbLib or .SchLib, pcb_\n"
        "on an open .PcbDoc, sch_ on an open .SchDoc, obj_ on either by the\n"
        "object type it is given (eTrackObject: the active board). A board\n"
        "tool aimed at a library can resolve another open board and report\n"
        "success for work you never asked for.\n"
        "\n"
        f"Before concluding that this server cannot do something, {reach}\n"
        "with what you are trying to do"
        + (',\nand backend="altium" (or other backends\' dead ends come too)'
           if (backend or DEFAULT_BACKEND).strip().lower() == "altium" else "")
        + ".\nIt names the tool and what it needs first, the tool you probably\n"
        "meant and why it acts on another document, and what is impossible,\n"
        "with the reason. tool_catalog searches the surface by name or\n"
        "category.\n"
        "\n"
        + briefed
        + ui
        + items
        + _UNITS
        + "\n"
        "A reply carrying \"update\" means a newer eda-agent is out. Tell\n"
        "the user what is new and ask; call server_update(apply=True) only\n"
        "after they agree.\n"
    )


SERVER_INSTRUCTIONS = build_server_instructions(ACTIVE_TOOLSET, ACTIVE_BACKEND)


def _starts_to_serve(argv: list[str], as_main: bool) -> bool:
    """Whether this process was started to serve MCP on stdio: as the
    ``eda-agent`` command, ``python -m eda_agent`` or ``python -m
    eda_agent.server``, with no subcommand or ``serve``."""
    first = (argv[0] if argv else "").replace("\\", "/").lower()
    name = first.rsplit("/", 1)[-1]
    launched = (as_main or name in ("eda-agent", "eda-agent.exe", "eda-agent-script.py")
                or first.endswith("eda_agent/__main__.py"))
    if not launched:
        return False
    args = iter(argv[1:])
    for arg in args:
        if arg in ("--backend", "--toolset"):
            next(args, None)
            continue
        if arg.startswith("-"):
            continue
        return arg == "serve"
    return True


def _lists_path() -> Optional[Path]:
    """Where a server keeps its tool, prompt and resource lists for the
    next one to answer with (early.py)."""
    try:
        return (Path(get_config().workspace_dir) / "cache"
                / f"lists-{ACTIVE_BACKEND}-{ACTIVE_TOOLSET.strip().lower()}.json")
    except Exception:  # noqa: BLE001 - then the session answers them
        return None


# A server started to serve answers the client's initialize request here,
# before the MCP library is loaded (early.py): loading it took 15 to 35
# seconds on a busy machine, longer than a client waits for the answer.
_SERVING = _starts_to_serve(sys.argv, __name__ == "__main__")
if _SERVING:
    from . import early
    if early.should_answer(sys.argv):
        from . import __version__
        from .stdin_handle import private_stdin
        _client_in = private_stdin()
        early.answer(_client_in, sys.stdout.buffer,
                     name=f"eda-agent-{ACTIVE_BACKEND}", version=__version__,
                     instructions=SERVER_INSTRUCTIONS)
        early.relay(_client_in, sys.stdout.buffer, lists_path=_lists_path(),
                    key_parts=(__version__, ACTIVE_BACKEND, ACTIVE_TOOLSET))


def _compact_json(body):
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def add_update_notice(result, news):
    """Put ``news`` under ``update`` on a tool result: in the structured
    copy and in the JSON text copy when the reply is an object, else as a
    text block of its own. A reply that already says ``update`` is kept."""
    import json
    from mcp.types import TextContent
    blocks, structured = (result if isinstance(result, tuple) else (result, None))
    if not isinstance(blocks, list):
        return result
    if isinstance(structured, dict) and "update" not in structured:
        structured = {**structured, "update": news}
    out, placed = [], False
    for block in blocks:
        text = getattr(block, "text", None)
        if not placed and isinstance(text, str) and text[:1] == "{":
            try:
                body = json.loads(text)
            except ValueError:
                body = None
            if isinstance(body, dict):
                body.setdefault("update", news)
                block = block.model_copy(update={"text": _compact_json(body)})
                placed = True
        out.append(block)
    if not placed:
        out.append(TextContent(type="text", text=_compact_json({"update": news})))
    return (out, structured) if isinstance(result, tuple) else out


def _tool_fn(server, name: str):
    """The function behind tool ``name``, or None for an unknown tool."""
    try:
        tool = server._tool_manager.get_tool(name)
        fn = tool.fn if tool is not None else None
    except Exception:  # noqa: BLE001
        fn = None
    if fn is None:
        spec = (getattr(server, "hidden", {}) or {}).get(name)
        fn = getattr(spec, "fn", None)
    return fn


def _tool_params(server, name: str) -> Optional[set]:
    """The argument names ``name`` takes, or None for an unknown tool."""
    import inspect
    fn = _tool_fn(server, name)
    if fn is None:
        return None
    try:
        return set(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return None


def _takes_any(server, name: str) -> bool:
    """Whether ``name`` takes keyword arguments of any name."""
    import inspect
    fn = _tool_fn(server, name)
    try:
        return fn is None or any(p.kind is p.VAR_KEYWORD
                                 for p in inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return True


def _unknown_names(args: dict, params: set) -> list[str]:
    """Arguments the tool takes in no spelling. The server's own check
    drops them without a word, so a misspelt name, or a list given under
    the wrong key, ran as if it had not been given."""
    from . import lengths
    bad = []
    for key in args:
        if key in params or not isinstance(key, str):
            continue
        m = lengths._SUFFIX.match(key)
        if m and any(f"{m.group('stem')}_{s}" in params or m.group("stem") in params
                     for s in ("mils", "mil", "mm")):
            continue
        bad.append(key)
    return bad


def _takes_line(params: set) -> str:
    names = sorted(p for p in params if p != "items")
    return ", ".join(names[:40]) + (", ..." if len(names) > 40 else "")


def _whole_params(server, name: str) -> set:
    """The arguments ``name`` takes as whole numbers (``int``, optional or
    not), which a converted length reaches rounded."""
    import inspect
    import re
    fn = _tool_fn(server, name)
    try:
        params = inspect.signature(fn).parameters.values() if fn else ()
    except (TypeError, ValueError):
        return set()
    whole = set()
    for p in params:
        text = p.annotation if isinstance(p.annotation, str) else repr(p.annotation)
        if re.search(r"\bint\b", text) \
                and not re.search(r"float|bool|list|dict|tuple|Any|str", text):
            whole.add(p.name)
    return whole


def _text_as_values(server, name: str, args):
    """``args`` with a list, an object or a number that was given as its
    JSON text read into the value, where ``name`` takes one.

    The server's own argument check reads such text (a client often sends
    a list as its JSON text, and "5" becomes 5.0 for a float), but only
    after the lengths were converted. A pad list given as text in a mil
    session reached a millimetre tool as it was, and the reply was
    converted back: every number 39.37 times too large, and a 3D model
    reported as "of another package". Text an argument takes as text (a
    ``str``) is left alone.
    """
    import inspect
    import json
    import re
    fn = _tool_fn(server, name)
    if fn is None or not isinstance(args, dict):
        return args
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return args
    out = None
    for key, value in args.items():
        p = params.get(key)
        if p is None or not isinstance(value, str):
            continue
        hint = p.annotation if isinstance(p.annotation, str) else repr(p.annotation)
        holds = re.search(r"list|dict|tuple|Sequence|Mapping|Any", hint)
        if re.search(r"\bstr\b", hint) and not holds:
            continue
        try:
            read = json.loads(value)
        except ValueError:
            continue
        if isinstance(read, bool) or read is None or isinstance(read, str):
            continue
        if isinstance(read, (int, float)) and (
                holds or not re.search(r"\b(float|int)\b", hint)):
            continue
        if out is None:
            out = dict(args)
        out[key] = read
    return args if out is None else out


#: Beside any tool's own arguments: the document (and project) the call is
#: about, by full path. Altium's Ensure puts it in front, inside its
#: project, before the tool runs, or refuses and nothing runs (#428, #491).
TARGET_KEYS = ("target_document", "target_project")


def _take_target(name: str, arguments: dict) -> tuple[dict, Optional[dict]]:
    """The call's arguments without ``target_document`` / ``target_project``,
    and the target they named (None when they named none). tool_invoke's
    may be given in its own arguments or in the tool's."""
    from .bridge.path_spelling import backslashed

    def take(args: dict) -> tuple[dict, dict]:
        found = {}
        for key in TARGET_KEYS:
            value = args.get(key)
            if value is None or value == "":
                continue
            if not isinstance(value, str):
                raise ValueError(f"{key} is a full path, not {type(value).__name__}")
            found[key] = backslashed(value.strip())
        if not any(k in args for k in TARGET_KEYS):
            return args, found
        return {k: v for k, v in args.items() if k not in TARGET_KEYS}, found

    if not isinstance(arguments, dict):
        return arguments, None
    arguments, target = take(arguments)
    inner = arguments.get("arguments") if name == "tool_invoke" else None
    if isinstance(inner, dict):
        inner, also = take(inner)
        for key, value in also.items():
            if target.get(key, value) != value:
                raise ValueError(f"{key} is named twice, as {target[key]} and {value}")
            target[key] = value
        arguments = {**arguments, "arguments": inner}
    if target and str(ACTIVE_BACKEND).strip().lower() not in ("altium", "both"):
        raise ValueError(", ".join(target) + " names an Altium document; "
                         f"this server runs the {ACTIVE_BACKEND} backend")
    return arguments, (target or None)


async def _ensure_target(target: dict) -> None:
    """Have Altium put the call's target in front, or raise its refusal
    with the code, before the tool's first command."""
    from .bridge.altium_bridge import get_bridge
    from .bridge.exceptions import AltiumError
    try:
        await get_bridge().ensure_target_async(
            target.get("target_document", ""), target.get("target_project", ""))
    except AltiumError as exc:
        code = getattr(exc, "code", "") or "TARGET_FAILED"
        raise ValueError(f"{code}: {exc}") from exc


def _lengths_in(server, name: str, arguments: dict):
    """The call's arguments as the tool takes them, and how to read its
    reply: ``(arguments, plan)``. A tool run through another (tool_invoke,
    a family tool, a list of items) is converted as itself."""
    from . import lengths
    from .tools.folds import FOLDS, _BUILT
    arguments, unit = lengths.call_unit(arguments)
    # tool_invoke's arguments, a family tool's args, a list of items.
    arguments = _text_as_values(server, name, arguments)

    def one(tool: str, args: dict) -> dict:
        params = _tool_params(server, tool)
        if params is None or not isinstance(args, dict):
            return args
        args = _text_as_values(server, tool, args)
        bad = lengths.unknown_unit_names(args, params)
        if bad:
            raise ValueError(f"{tool} takes no {', '.join(bad)}")
        bad = [] if _takes_any(server, tool) else _unknown_names(args, params)
        if bad:
            where = (f". {lengths.OVERRIDE} goes beside the call's own arguments: "
                     f"with tool_invoke beside name, not inside arguments"
                     if lengths.OVERRIDE in bad else "")
            raise ValueError(f"{tool} takes no argument {', '.join(bad)}; "
                             f"it takes {_takes_line(params)}{where}")
        # A list given as a file is read here, so its lengths are
        # converted like the same list given inline.
        key = lengths.FILE_LISTS.get(tool)
        if key and args.get("file"):
            from .tools.pcb import items_from_file
            listed, refusal = items_from_file(args.get(key), args["file"], key)
            if refusal:
                raise ValueError(refusal["error"])
            args = {**{k: v for k, v in args.items() if k != "file"}, key: listed}
        converted = lengths.args_in(tool, args, unit, params,
                                    whole=_whole_params(server, tool))
        # A place Altium cannot hold wraps to the other side of the origin,
        # and one off a board's area cannot be reached again.
        far = lengths.out_of_reach(tool, converted, unit)
        if far:
            raise ValueError(far)
        return converted

    if name == "tool_invoke" and isinstance(arguments.get("arguments"), dict):
        inner = str(arguments.get("name") or "")
        if inner in _BUILT:
            converted, plan = _lengths_in(server, inner, arguments["arguments"])
            return {**arguments, "arguments": converted}, ("invoke", unit, inner, plan)
        args = one(inner, arguments["arguments"])
        return {**arguments, "arguments": args}, ("invoke", unit, inner, ("tool", unit, inner, args))
    if name in _BUILT:
        key = FOLDS[name].key

        def member(call: dict):
            tool = _BUILT[name].get(str(call.get(key) or "").strip())
            if tool is None or not isinstance(call.get("args"), dict):
                return call, ("tool", unit, "", {})
            args = one(tool, call["args"])
            return {**call, "args": args}, ("tool", unit, tool, args)

        if isinstance(arguments.get("items"), list):
            done = [member(c) if isinstance(c, dict) else (c, ("tool", unit, "", {}))
                    for c in arguments["items"]]
            return ({**arguments, "items": [c for c, _ in done]},
                    ("items", unit, [p for _, p in done]))
        call, plan = member(arguments)
        return call, plan
    args = one(name, arguments)
    return args, ("tool", unit, name, args)


def _reply_lengths(body, plan):
    from . import lengths
    kind, unit = plan[0], plan[1]
    if kind == "tool":
        tool, args = plan[2], plan[3]
        if not tool:
            return {**body, lengths.OVERRIDE: unit} if isinstance(body, dict) else body
        return lengths.reply_in(tool, body, unit, args)
    if kind == "invoke":
        if isinstance(body, dict) and "result" in body:
            return {**body, "result": _reply_lengths(body["result"], plan[3]),
                    lengths.OVERRIDE: unit}
        return body
    if kind == "items":
        if isinstance(body, dict) and isinstance(body.get("items"), list):
            items = [_reply_lengths(r, p) if i < len(plan[2]) else r
                     for i, (r, p) in enumerate(zip(body["items"], plan[2]))]
            return {**body, "items": items, lengths.OVERRIDE: unit}
        return body
    return body


def _format_result(result, plan):
    """Convert lengths and compact FastMCP's indented text in one pass."""
    blocks, structured = (result if isinstance(result, tuple) else (result, None))
    original = structured
    if plan is not None and isinstance(structured, dict):
        if set(structured) == {"result"}:
            structured = {"result": _reply_lengths(structured["result"], plan)}
        else:
            structured = _reply_lengths(structured, plan)
    if isinstance(blocks, list):
        out = []
        for block in blocks:
            text = getattr(block, "text", None)
            if isinstance(text, str) and text[:1] in ("{", "["):
                # A normal dict reply has two identical copies. Compare
                # against FastMCP's serialization before reusing the unit
                # conversion: wrapped lists and custom text can differ.
                if (len(blocks) == 1 and isinstance(original, dict)
                        and original.keys() != {"result"}
                        and text == _JSON.dump_json(original, indent=2).decode()):
                    compact = _JSON.dump_json(structured).decode()
                else:
                    try:
                        body = json.loads(text)
                    except ValueError:
                        out.append(block)
                        continue
                    if plan is not None:
                        body = _reply_lengths(body, plan)
                    compact = _compact_json(body)
                if plan is not None or len(compact) < len(text):
                    block = block.model_copy(update={"text": compact})
            out.append(block)
        blocks = out
    return (blocks, structured) if isinstance(result, tuple) else blocks


class _FirstLine:
    """A text stream that yields ``first`` and then the lines of ``rest``."""

    def __init__(self, first: str, rest) -> None:
        self._first, self._rest = first, rest

    def __aiter__(self):
        return self._lines()

    async def _lines(self):
        yield self._first
        async for line in self._rest:
            yield line


class _DropEarlyAnswer:
    """The session's output, less its answer to the copied initialize,
    written to the binary stream ``out``."""

    def __init__(self, out) -> None:
        self._out = out

    async def write(self, text: str):
        import anyio

        from . import early
        if early.drops(text.rstrip("\n")):
            return len(text)
        # Under the lock the relay answers with (early.write_line).
        await anyio.to_thread.run_sync(early.write_line, self._out,
                                       text.encode("utf-8"))
        return len(text)

    async def flush(self) -> None:
        pass


def _drop_answers_to_cancelled_requests() -> None:
    """A call the client cancels just as it finishes is answered twice:
    the cancel sends its error reply, then the finished call its own,
    which the MCP library refuses with an AssertionError that stops the
    whole server. The second answer is dropped instead; any other
    request answered twice still raises."""
    from mcp.shared.session import RequestResponder

    respond = RequestResponder.respond
    if getattr(respond, "_drops_after_cancel", False):
        return

    async def respond_unless_cancelled(self, response):
        if self._completed and self.cancelled:
            logging.getLogger("eda_agent").info(
                "request %s was cancelled; its late answer is dropped",
                self.request_id)
            return
        await respond(self, response)

    respond_unless_cancelled._drops_after_cancel = True
    RequestResponder.respond = respond_unless_cancelled


from mcp.server.fastmcp import FastMCP  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402

_JSON = TypeAdapter(Any)


class _CompactFastMCP(FastMCP):
    """FastMCP whose tool results carry compact JSON text, and the news of
    a newer eda-agent on the first reply after it is found; requests are
    read from a private copy of standard input (stdin_handle.py).

    Both copies carry the session's length units and update notices.
    Only the text copy needs whitespace removed.
    """

    async def run_stdio_async(self) -> None:
        from io import TextIOWrapper

        import anyio
        from mcp.server.stdio import stdio_server

        from . import early
        from .stdin_handle import private_stdin

        _drop_answers_to_cancelled_requests()
        raw = early.state.stdin or private_stdin()
        stdin = anyio.wrap_file(TextIOWrapper(raw, encoding="utf-8", errors="replace"))
        stdout = None
        if early.state.out is not None:
            # The client was answered before the library loaded (early.py):
            # the session's answer to its copy of initialize is dropped.
            stdout = _DropEarlyAnswer(early.state.out)
        if early.state.first is not None:
            stdin = _FirstLine(early.state.first.decode("utf-8", "replace"), stdin)
        async with stdio_server(stdin=stdin, stdout=stdout) as (read_stream, write_stream):
            await self._mcp_server.run(read_stream, write_stream,
                                       self._mcp_server.create_initialization_options())

    # Until the tools are registered (_register_tools), everything that
    # reads them waits; the handshake does not.
    async def list_tools(self):
        await _tools_ready()
        return await super().list_tools()

    async def list_prompts(self):
        await _tools_ready()
        return await super().list_prompts()

    async def get_prompt(self, name, arguments=None):
        await _tools_ready()
        return await super().get_prompt(name, arguments)

    async def list_resources(self):
        await _tools_ready()
        return await super().list_resources()

    async def list_resource_templates(self):
        await _tools_ready()
        return await super().list_resource_templates()

    async def read_resource(self, uri):
        await _tools_ready()
        return await super().read_resource(uri)

    async def call_tool(self, name, arguments):
        await _tools_ready()
        logger.info("Tool call: %s", name)
        # Lengths are given and returned in the session's unit; the tools
        # work in their own (lengths.py). Only the outermost call converts:
        # tool_invoke and the family tools call others through here.
        from . import lengths
        target = None
        if lengths.inside():
            plan = None
        else:
            # A document named beside the arguments is put in front first.
            arguments, target = _take_target(name, arguments or {})
            arguments, plan = _lengths_in(self, name, arguments or {})
        # Its commands to Altium take one turn together (Main.pas
        # ScanForRequestFile), and the turn passes on when it returns.
        from .bridge.altium_bridge import tool_call
        outermost = plan is not None
        given = arguments
        started = time.monotonic()
        token = lengths.enter()
        try:
            with tool_call(name):
                if target:
                    await _ensure_target(target)
                result = await super().call_tool(name, arguments)
        except BaseException:
            if outermost:
                _count_usage(name, given, None, time.monotonic() - started, ok=False)
            raise
        finally:
            lengths.leave(token)
        result = _format_result(result, plan)
        try:
            from . import updates
            news = updates.notice_once()
        except Exception:  # noqa: BLE001  news never breaks a tool
            news = None
        if news:
            result = add_update_notice(result, news)
        if outermost:
            _count_usage(name, given, result, time.monotonic() - started)
        return result


def _count_usage(name: str, arguments: Any, result: Any, seconds: float,
                 ok: bool = True) -> None:
    """One line of diag/usage for a call the client made. tool_invoke is
    counted under the tool it ran as well."""
    try:
        from .diag import usage
        if not usage.enabled():
            return
        from .bridge.altium_bridge import _SESSION_TAG
        member = ""
        if name == "tool_invoke" and isinstance(arguments, dict):
            member = str(arguments.get("name") or arguments.get("tool") or "")
        usage.record(name, arguments, result, seconds, session=_SESSION_TAG,
                     member=member, ok=ok)
    except Exception:  # noqa: BLE001 - a count never breaks a tool
        pass


# Create global FastMCP instance, named for the backend so a client that
# lists several eda-agent servers can tell them apart.
mcp = _CompactFastMCP(
    f"eda-agent-{ACTIVE_BACKEND.strip().lower() or DEFAULT_BACKEND}",
    instructions=SERVER_INSTRUCTIONS,
)
# Reported as eda-agent's version, as the early answer reports it.
from . import __version__ as _VERSION  # noqa: E402
mcp._mcp_server.version = _VERSION


def _with_list_changes(create):
    """The session says the tool list can change: a server whose tools
    differ from the lists answered for it says so (_save_lists)."""
    from mcp.server.lowlevel.server import NotificationOptions

    def options(notification_options=None, experimental_capabilities=None):
        return create(notification_options or NotificationOptions(tools_changed=True),
                      experimental_capabilities or {})
    return options


mcp._mcp_server.create_initialization_options = _with_list_changes(
    mcp._mcp_server.create_initialization_options)

# Registering the tools takes tens of seconds (a pydantic model and a JSON
# schema for each of several hundred tools), and an MCP client gives a
# server about 30 seconds to answer its first message. A server started to
# serve therefore answers first and registers in the background
# (serve_mcp); the tool list, tool calls and prompts wait until it is done
# (_CompactFastMCP). Imported for anything else, tests included, it
# registers here, so ``mcp`` holds every tool once the import returns.
_TOOLS_READY = threading.Event()
_TOOLS_FAILED: list[str] = []
_REGISTERING = threading.Lock()


def _register_tools() -> None:
    """Register the selected backend's tools on ``mcp``, once."""
    global ACTIVE_BACKEND
    with _REGISTERING:
        if _TOOLS_READY.is_set():
            return
        try:
            # The normalised name: an unrecognised value falls back to the
            # default.
            ACTIVE_BACKEND = register_backend(mcp, ACTIVE_BACKEND, ACTIVE_TOOLSET)
        except BaseException as exc:  # noqa: BLE001 - told to every caller
            logger.exception("The tools failed to register")
            _TOOLS_FAILED.append(f"{type(exc).__name__}: {exc}")
        finally:
            _TOOLS_READY.set()


async def _list_results() -> dict:
    """The four lists as the session answers them."""
    from mcp import types

    server = mcp._mcp_server
    requests = {
        "tools/list": types.ListToolsRequest(method="tools/list"),
        "prompts/list": types.ListPromptsRequest(method="prompts/list"),
        "resources/list": types.ListResourcesRequest(method="resources/list"),
        "resources/templates/list": types.ListResourceTemplatesRequest(
            method="resources/templates/list"),
    }
    results = {}
    for method, request in requests.items():
        handler = server.request_handlers.get(type(request))
        if handler is None:
            continue
        reply = await handler(request)
        results[method] = reply.root.model_dump(by_alias=True, mode="json",
                                                exclude_none=True)
    return results


def _save_lists() -> None:
    """Keep the lists for the next server (early.py), and tell the client
    when one it was answered with from the saved lists has changed."""
    from . import __version__, early
    import anyio

    path = _lists_path()
    if path is None or _TOOLS_FAILED:
        return
    results = anyio.run(_list_results)
    try:
        early.save_lists(path, early.lists_key(__version__, ACTIVE_BACKEND, ACTIVE_TOOLSET),
                         results)
    except OSError as exc:
        # Another server is reading them; the client is still told below.
        logger.info("Could not keep the tool lists for the next server: %s", exc)
    notices = {"tools/list": "notifications/tools/list_changed",
               "prompts/list": "notifications/prompts/list_changed",
               "resources/list": "notifications/resources/list_changed",
               "resources/templates/list": "notifications/resources/list_changed"}
    sent = set()
    for method, given in list(early.state.served.items()):
        notice = notices[method]
        if results.get(method) != given and notice not in sent and early.state.out:
            sent.add(notice)
            logger.info("The %s given from the saved lists changed; telling the client", method)
            early.write_line(early.state.out, json.dumps(
                {"jsonrpc": "2.0", "method": notice}).encode("utf-8") + b"\n")


def _register_and_save_lists() -> None:
    _register_tools()
    try:
        _save_lists()
    except Exception:  # noqa: BLE001 - the next server answers from its own
        logger.exception("Could not keep the tool lists for the next server")


def wait_for_tools(timeout: Optional[float] = None) -> bool:
    """Whether the tools are registered, waiting up to ``timeout`` seconds."""
    return _TOOLS_READY.wait(timeout)


async def _tools_ready() -> None:
    if not _TOOLS_READY.is_set():
        import anyio
        await anyio.to_thread.run_sync(_TOOLS_READY.wait)
    if _TOOLS_FAILED:
        raise RuntimeError(f"eda-agent's tools failed to register: {_TOOLS_FAILED[0]}. "
                           "The server log has the traceback.")


if not _SERVING:
    _register_tools()


def _probe_port_owner(host: str, port: int) -> Optional[int]:
    """Return the OS pid that owns ``host:port`` if it's already bound, else None.

    Used at startup to detect the orphan-MCP-server situation: a previous
    eda-agent instance failed to exit on stdio EOF and is still holding
    port 8766, so this new instance's Flask thread will silently fail to
    bind. Surfacing the owning pid + a kill hint turns a confusing
    "dashboard not loading new endpoints" experience into one obvious fix.
    """
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        for conn in psutil.net_connections(kind="tcp"):
            la = conn.laddr
            if la and la.port == port and conn.status == "LISTEN":
                return conn.pid
    except (psutil.AccessDenied, OSError):
        return None
    return None


def _dashboard_disabled_via_env() -> bool:
    """Check the env vars that opt out of the dashboard.

    Accepts any of:
      EDA_AGENT_NO_DASHBOARD=1      (original name)
      EDA_AGENT_DISABLE_DASHBOARD=1 (alias requested in GH issue #4)
      EDA_AGENT_HEADLESS=1          (alias)
    Reading all three keeps existing setups working while matching the
    naming pattern users / docs may have settled on.
    """
    import os
    for key in ("EDA_AGENT_NO_DASHBOARD",
                "EDA_AGENT_DISABLE_DASHBOARD",
                "EDA_AGENT_HEADLESS"):
        if os.environ.get(key, "").strip() in ("1", "true", "yes", "on"):
            return True
    return False


def _take_over_dashboard(host: str, port: int, owner_pid: int,
                         wait: float = 6.0) -> bool:
    """Ask the dashboard holding the port to stop when this copy's code is
    newer, and wait for the port. False when it is as new or newer, or too
    old to be asked (it predates the handover and keeps the port until its
    session ends)."""
    import json
    import time
    import urllib.request
    from .web.dashboard import code_stamp
    base = f"http://{host}:{port}"
    try:
        with urllib.request.urlopen(base + "/api/dashboard/info", timeout=2) as r:
            theirs = float(json.loads(r.read()).get("code") or 0)
    except Exception:                                    # noqa: BLE001
        logger.info("dashboard on port %s (pid %s) is too old to hand over", port, owner_pid)
        return False
    mine = code_stamp()
    if mine <= theirs:
        return False
    try:
        req = urllib.request.Request(base + "/api/dashboard/yield", method="POST",
                                     data=json.dumps({"code": mine}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2) as r:
            if not json.loads(r.read()).get("yielding"):
                return False
    except Exception:                                    # noqa: BLE001
        return False
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if _probe_port_owner(host, port) in (None, os.getpid()):
            logger.info("dashboard on port %s handed over by pid %s", port, owner_pid)
            return True
        time.sleep(0.2)
    return False


def _spawn_dashboard_background(host: str, port: int) -> "Optional[object]":
    """Start the local web dashboard on a background thread.

    Two ways the dashboard runs:
      1. Auto-spawned in-process when MCP starts (this function) -- the
         common case when the user opens Claude with the MCP server.
         Dies when MCP exits.
      2. Manually via `eda-agent dashboard --port 8766` in a terminal --
         a standalone process the user controls.

    Returns the Werkzeug server handle so the caller can ``.shutdown()``
    it on stdio EOF. Werkzeug's request-handler threads aren't daemonic,
    so without the explicit shutdown the process can't exit and the
    next /mcp reconnect ends up with port 8766 still held by the orphan.
    """
    import os
    import threading

    if _dashboard_disabled_via_env():
        logger.info("dashboard disabled via env var (no/disable/headless)")
        return None

    # If port is already bound -- probably a manually-launched standalone
    # `eda-agent dashboard` -- skip with an info log. The MCP server
    # works fine without an in-process dashboard.
    owner_pid = _probe_port_owner(host, port)
    if owner_pid is not None and owner_pid != os.getpid()             and not _take_over_dashboard(host, port, owner_pid):
        logger.info(
            "dashboard already running on port %s (pid %s) -- not "
            "spawning another. http://%s:%s/", port, owner_pid, host, port,
        )
        return {"already_running": True, "owner_pid": owner_pid}

    server_holder: dict[str, object] = {}

    def _run():
        try:
            from werkzeug.serving import make_server
            from .web.dashboard import create_app
            app = create_app()
            import logging as _log
            _log.getLogger("werkzeug").setLevel(_log.WARNING)
            srv = make_server(host, port, app, threaded=True)
            server_holder["srv"] = srv
            from .web import dashboard as _dash
            _dash.SHUTDOWN["stop"] = srv.shutdown
            srv.serve_forever()
        except OSError as e:
            logger.warning("dashboard could not bind %s:%s (%s)",
                           host, port, e)
        except Exception as e:
            logger.warning("dashboard background thread crashed: %s", e)

    t = threading.Thread(target=_run, name="dashboard-server", daemon=True)
    t.start()
    logger.info("dashboard scheduled on http://%s:%s/", host, port)
    server_holder["thread"] = t
    return server_holder


def serve_mcp(no_dashboard: bool = False) -> int:
    """Start the MCP server on stdio. This is the default mode -- it's
    what an MCP-compatible client calls when it invokes `eda-agent` with no args.

    Passing ``no_dashboard=True`` (or setting any of the supported env
    vars listed in ``_dashboard_disabled_via_env``) skips the dashboard
    background thread entirely. Strict MCP clients (Codex, MCP CLI, etc)
    do not tolerate ANY noise on stdio, and even with the dashboard
    running silently a stray print from a transitive import can corrupt
    the JSON-RPC stream. Headless mode is the safe default for those
    clients.
    """
    # CRITICAL ORDER: install the thread-aware stdio guard BEFORE any
    # other module gets a chance to print. Strict MCP stdio clients
    # (Codex etc) close the transport on the first non-JSON byte. The
    # guard sends background-thread writes to stderr while keeping the
    # main thread's stdout intact for the MCP JSON-RPC stream.
    _install_stdio_guard()
    sys.stdout.flush()

    from . import launch_guard
    launcher = launch_guard.script_launcher()
    if launcher:
        print(launch_guard.refusal(launcher), file=sys.stderr, flush=True)
        return 2

    # The tools register while the client is answered (see _register_tools).
    if not _TOOLS_READY.is_set():
        threading.Thread(target=_register_and_save_lists, name="register-tools",
                         daemon=True).start()

    setup_logging()
    from .diag.health import runtime_identity
    logger.info("Starting EDA Agent MCP Server, %s", runtime_identity())

    config = get_config()
    config.ensure_workspace()
    logger.info("Workspace directory: %s", config.workspace_dir)

    # Trim the logs, old checkpoints and old screenshots. Off the main
    # thread so a large prune never delays the MCP handshake.
    from . import housekeeping
    threading.Thread(target=housekeeping.run, args=(config.workspace_dir,),
                     name="workspace-housekeeping", daemon=True).start()

    # Record this server and warn (stderr only) about others on the same
    # workspace. Never refuses and never stops anything: several sessions
    # at once are allowed. app_ping and app_get_status repeat the warning.
    from . import server_registry
    server_registry.register(config.workspace_dir)

    # Everything else a server sets up beside its tools runs off the main
    # thread, so the client's first message is answered without waiting on
    # it: the COM library the panel scroller loads, the dashboard's web
    # server and the update check took seconds there on a busy machine,
    # inside the 30 seconds a client gives a server to answer.
    dash_holder: list = []
    headless = no_dashboard or _dashboard_disabled_via_env()
    if headless and str(ACTIVE_BACKEND).strip().lower() in ("altium", "both"):
        # The dashboard opens the pages the status window's Help and Sponsor
        # buttons ask for; without one this server does, from its start.
        from .web import links
        links.start(config.workspace_dir)

    def start_extras() -> None:
        try:
            # The first 3D model would otherwise wait on a cold CadQuery import.
            from .design.models3d import warm_cadquery
            warm_cadquery()
            # Once a day at most, while the server runs: a newer eda-agent is
            # then reported on the next tool reply and by app_ping and
            # app_context, never installed unasked.
            from . import updates
            updates.start_background_check()
            # Altium never runs the panel's own wheel events, so the server
            # scrolls the Config tab while the cursor is over it.
            from .ui import panel_wheel
            panel_wheel.start()
            duplicate = server_registry.duplicate_warning(
                server_registry.others(config.workspace_dir))
            if duplicate:
                logger.warning("%s", duplicate)
            # The web dashboard, in-process. Skipped for headless / strict
            # MCP clients that can't tolerate dashboard side-effects.
            if headless:
                logger.info("headless mode -- dashboard not started")
            else:
                dash_holder.append(_spawn_dashboard_background(host="127.0.0.1", port=8766))
        except Exception:  # noqa: BLE001 - none of these is needed to serve
            logger.exception("A startup step beside the tools failed")

    threading.Thread(target=start_extras, name="startup-extras", daemon=True).start()

    code = 0
    try:
        code = _run_stdio(lambda: mcp.run(transport="stdio"))
    finally:
        dash = dash_holder[0] if dash_holder else None
        # Shut down the in-process Werkzeug server so the process can
        # actually exit. Werkzeug's request-handler threads aren't
        # daemonic, so without this they keep the process alive past
        # stdio-EOF and the next /mcp reconnect ends up with port 8766
        # still held by the orphan.
        if dash and isinstance(dash, dict):
            srv = dash.get("srv")
            try:
                if srv is not None and hasattr(srv, "shutdown"):
                    srv.shutdown()  # type: ignore[attr-defined]
            except Exception as e:
                logger.debug("dashboard shutdown raised: %s", e)
        # Before _exit, which skips atexit. A record left by a crash is
        # removed by the next server that reads the folder.
        server_registry.unregister(config.workspace_dir)
        import os as _os
        _os._exit(code)
    return code


def _run_stdio(run) -> int:
    """Run the MCP loop and say what ended it: 0 when the client closed the
    connection, 1 with the error on stderr and in the server log when the
    loop raised.

    serve_mcp leaves through os._exit, which prints no traceback. An error
    in the loop therefore ended the server with exit code 0 and not a
    word, and to the client a server that had died looked like one that
    was slow to start.
    """
    try:
        run()
    except Exception:
        logger.exception("The MCP server stopped on an error")
        try:
            sys.stderr.flush()
        except Exception:  # stderr closed with the client: nothing to flush
            pass
        return 1
    return 0


def _start_again(command: list[str]) -> int:
    """Run the server again with the environment as it now is, keeping the
    client's connection.

    On Windows os.execv does not replace the process: it starts a new one
    and ends this one. An MCP client holds the pipes of the process it
    started, so its connection ended there, and the new server read a
    closed input and left without a word; the client waited out its whole
    connect limit. There the new server runs as a child on this process's
    own stdin and stdout, and this one stays until it ends and passes its
    exit code on. Elsewhere execv replaces the process and the pipes stay.
    """
    if os.name != "nt":
        os.execv(command[0], command)
    import subprocess

    from .noconsole import no_window
    try:
        # No stdin, stdout or stderr given: the child reads and writes the
        # client's own pipes.
        return subprocess.call(command, **no_window())
    except KeyboardInterrupt:
        return 130


def main() -> int:
    """CLI entry point.

    Subcommands:
      serve             -- run the MCP server (default when no args given)
      scripts-path      -- print the path to the bundled DelphiScript files
      install-scripts   -- copy bundled scripts to a chosen directory
      easyeda-extension -- locate or build the EasyEDA extension
      relaunch          -- start the bridge script in the running Altium

    IMPORTANT: when invoked with no arguments, this MUST start the MCP
    server on stdio -- MCP-compatible clients rely on that behaviour.
    """
    parser = argparse.ArgumentParser(
        prog="eda-agent",
        description=(
            "MCP server bridge for Altium Designer. "
            "Run with no arguments to start the MCP server on stdio."
        ),
    )
    # The bug-report template and CONTRIBUTING both ask reporters for
    # `eda-agent --version`. Without this the flag was an argparse error,
    # so the first thing a bug reporter was told to run did not work.
    from . import __version__ as _pkg_version
    parser.add_argument(
        "--version", action="version",
        version=f"eda-agent {_pkg_version}",
    )
    # Top-level flag so `eda-agent --no-dashboard` works without the
    # `serve` subcommand. Important: most MCP clients invoke the binary
    # with NO arguments, so this needs to attach at the top level.
    parser.add_argument(
        "--no-dashboard", action="store_true",
        help=("Skip the in-process web dashboard. Required by strict "
              "MCP stdio clients (Codex, etc) that can't tolerate the "
              "dashboard thread's side-effects. Equivalent to setting "
              "EDA_AGENT_DISABLE_DASHBOARD=1 / EDA_AGENT_HEADLESS=1."),
    )
    parser.add_argument(
        "--headless", action="store_true",
        help="Alias for --no-dashboard.",
    )
    # Top-level so `eda-agent --backend kicad` works with no subcommand, the
    # way MCP clients invoke the binary. The real selection happens at import
    # from EDA_AGENT_BACKEND; when this flag names a different backend we
    # re-exec with that env set so registration runs against the right one.
    parser.add_argument(
        # Choices come from BACKENDS rather than a literal list: adding a
        # backend to the registry and forgetting this line rejects the new
        # name here while EDA_AGENT_BACKEND accepts it, so the flag and the
        # variable disagree about what exists. That is how 'easyeda' was
        # unreachable from the CLI after the backend itself worked.
        "--backend", choices=BACKENDS, default=None,
        help=("Which EDA tool to drive (default: altium). Selects the tool "
              "surface: 'altium' is the full Altium suite, 'kicad' the "
              "KiCad-native tools, 'easyeda' the EasyEDA Pro tools, 'both' "
              "the union of Altium and KiCad. Equivalent to setting "
              "EDA_AGENT_BACKEND."),
    )
    parser.add_argument(
        "--toolset", choices=TOOLSETS, default=None,
        help=("How many tools to advertise (default: full). 'minimal' "
              "exposes only tool_catalog and tool_invoke, keeping every "
              "other tool reachable through them, for MCP clients that "
              "limit tool count or are slow to load hundreds of schemas. "
              "Equivalent to setting EDA_AGENT_TOOLSET."),
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    # serve -- default when no args given
    serve_p = subparsers.add_parser(
        "serve",
        help="Run the MCP server on stdio (default when no args given)",
    )
    serve_p.add_argument(
        "--no-dashboard", action="store_true",
        help="Skip the in-process web dashboard (see top-level flag).",
    )
    serve_p.add_argument(
        "--headless", action="store_true",
        help="Alias for --no-dashboard.",
    )
    serve_p.add_argument(
        "--backend", choices=BACKENDS, default=None,
        help="Which EDA tool to drive (see top-level flag).",
    )

    # scripts-path
    subparsers.add_parser(
        "scripts-path",
        help="Print the path to the bundled DelphiScript files",
    )

    # install-scripts
    install_p = subparsers.add_parser(
        "install-scripts",
        help="Copy bundled scripts to a directory of your choice",
    )
    install_p.add_argument(
        "--dest",
        help=r"Destination directory (default: %%USERPROFILE%%\EDA Agent\scripts)",
    )
    install_p.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing scripts without prompting",
    )

    # easyeda-extension -- where the editor half is, and building it
    ext_p = subparsers.add_parser(
        "easyeda-extension",
        help=("Print where the EasyEDA extension source is (path), or "
              "build the .eext to import into EasyEDA Pro (build; needs "
              "Node.js)."),
    )
    ext_p.add_argument("action", choices=["path", "build"])
    ext_p.add_argument(
        "--out", default=None, metavar="DIR",
        help=("Folder to build in. An installed copy is built beside the "
              "default workspace unless this is given; a checkout builds "
              "in place."),
    )

    # relaunch -- start the bridge script in the running Altium, on request
    relaunch_p = subparsers.add_parser(
        "relaunch",
        help=("Ask the running Altium to run StartMCPServer from the "
              "installed script project. Leaves pending requests alone and "
              "does nothing if the bridge already answers."),
    )
    relaunch_p.add_argument("--prjscr", default=None, metavar="PATH",
                            help="Script project to run (default: the "
                                 "install-scripts destination).")
    relaunch_p.add_argument("--dry-run", action="store_true",
                            help="Print the command instead of running it.")
    relaunch_p.add_argument("--force", action="store_true",
                            help="Run it even when the bridge answers a ping.")
    relaunch_p.add_argument("--restart", action="store_true",
                            help="Stop the running loop after its current "
                                 "command and start it again (after "
                                 "install-scripts). Other sessions' calls "
                                 "wait through it instead of failing.")

    # update -- pull a newer eda-agent into this clone, after asking
    update_p = subparsers.add_parser(
        "update",
        help=("Show what a newer eda-agent brings and, once you agree, "
              "fast-forward this clone, reinstall if needed, copy the "
              "scripts and restart the Altium loop."),
    )
    update_p.add_argument("--check", action="store_true",
                          help="Only show what an update would bring.")
    update_p.add_argument("--yes", action="store_true",
                          help="Update without asking.")
    update_p.add_argument("--no-relaunch", action="store_true",
                          help="Leave the Altium loop running the old scripts.")

    perf_p = subparsers.add_parser(
        "perf", help="Summarize Altium command timings offline, slowest totals first",
    )
    perf_p.add_argument("--log", type=Path, help="Defaults to the workspace activity.log")
    perf_p.add_argument("--prefix", default="", help="Only include matching request ID prefixes")
    perf_p.add_argument("--json", action="store_true", help="Print machine-readable aggregates")

    # health -- offline, fast
    subparsers.add_parser(
        "health",
        help="Fast offline preconditions (workspace, pointer file, scripts)",
    )

    # doctor -- full preflight, talks to Altium
    doctor_p = subparsers.add_parser(
        "doctor",
        help="Full preflight: workspace + Altium + version + canary IPC calls",
    )
    doctor_p.add_argument(
        "--library",
        action="append",
        default=[],
        metavar="PATH",
        help=(
            "Optional .SchLib path to test reachability. Repeat for "
            "multiple libs. The doctor never crawls; it only tests "
            "paths you supply."
        ),
    )
    doctor_p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON instead of the text report.",
    )

    # dashboard -- local web UI for the MCP bridge
    dash_p = subparsers.add_parser(
        "dashboard",
        help=(
            "Launch the local web dashboard. Open http://127.0.0.1:8766 "
            "to see live MCP activity, performance, and health. The "
            "in-Altium status form has an 'Open Dashboard' button that "
            "auto-launches this server's URL via a workspace sentinel."
        ),
    )
    dash_p.add_argument("--host", default="127.0.0.1",
                        choices=("127.0.0.1", "localhost", "::1"),
                        help="A loopback address; the dashboard is never "
                             "served to another machine.")
    dash_p.add_argument("--port", type=int, default=8766)
    dash_p.add_argument("--debug", action="store_true")

    # altium365-login -- sign in to Nexar once for the Altium 365 tools
    subparsers.add_parser(
        "altium365-login",
        help=("Sign in to Nexar in the browser for the altium365_ tools "
              "(needs EDA_AGENT_NEXAR_APP_ID). The workspace route needs no "
              "sign-in: set EDA_AGENT_ALTIUM365_DOMAIN and EDA_AGENT_ALTIUM365_TOKEN."),
    )
    subparsers.add_parser(
        "altium365-logout",
        help="Forget the saved Nexar login of altium365-login.",
    )

    # usage -- estimated tokens and time per tool
    usage_p = subparsers.add_parser(
        "usage",
        help=("Estimated tokens and time per tool over the last days, "
              "heaviest first (EDA_AGENT_USAGE_OFF=1 stops the recording)."),
    )
    usage_p.add_argument("--days", type=int, default=7)
    usage_p.add_argument("--top", type=int, default=25)
    usage_p.add_argument("--json", action="store_true")

    # sdk-reach -- how much of Altium's SDK the property tools reach
    sdk_p = subparsers.add_parser(
        "sdk-reach",
        help=("Count the properties Altium's SDK declares on each object type "
              "and the share obj_query/obj_modify reach. Reads the SDK index in "
              "reference/altium_sdk (or EDA_AGENT_SDK_INDEX)."),
    )
    sdk_p.add_argument("--detail", type=int, default=0, metavar="N",
                       help="List up to N properties not reached, per type.")
    sdk_p.add_argument("--json", action="store_true",
                       help="Every type with every name not reached, as JSON.")

    # stop-dashboard -- terminate the dashboard process by PID file
    stop_dash_p = subparsers.add_parser(
        "stop-dashboard",
        help=("Stop the dashboard process (reads workspace/dashboard.pid). "
              "Use this when the dashboard was launched detached by the "
              "Altium script and you want to kill it without rebooting."),
    )

    # calc -- the offline engineering calculators, without an MCP client.
    calc_p = subparsers.add_parser(
        "calc",
        help=("Run an engineering calculator: `eda-agent calc fusing-current "
              "seconds=1 area_sq_mils=103`. `eda-agent calc` lists them; "
              "`eda-agent calc NAME --help` shows a calculator's inputs."),
    )
    calc_p.add_argument("name", nargs="?", help="Calculator name.")
    calc_p.add_argument("inputs", nargs="*", metavar="KEY=VALUE",
                        help="Inputs, named as the calculator's arguments.")
    calc_p.add_argument("--json", action="store_true", help="Emit JSON.")

    args = parser.parse_args()

    # Backend was already registered at import from EDA_AGENT_BACKEND. If
    # --backend asks for a different one, re-exec once with the env set so the
    # reload registers the right tool surface. MCP clients pass the backend via
    # env, not this flag, so their startup never re-execs. A sentinel prevents
    # an exec loop if the child somehow disagrees.
    # --toolset needs the same treatment for the same reason: the surface
    # is chosen at import, so changing it after parsing is too late.
    requested = getattr(args, "backend", None)
    requested_toolset = getattr(args, "toolset", None)
    needs_backend = bool(requested) and requested != ACTIVE_BACKEND
    needs_toolset = (bool(requested_toolset)
                     and requested_toolset != ACTIVE_TOOLSET)
    if ((needs_backend or needs_toolset)
            and not os.environ.get("_EDA_AGENT_BACKEND_REEXEC")):
        if needs_backend:
            os.environ["EDA_AGENT_BACKEND"] = requested
        if needs_toolset:
            os.environ["EDA_AGENT_TOOLSET"] = requested_toolset
        os.environ["_EDA_AGENT_BACKEND_REEXEC"] = "1"
        return _start_again([sys.executable, "-m", "eda_agent.server",
                             *sys.argv[1:]])

    if (args.command is None or args.command == "serve") \
            and os.environ.get("EDA_AGENT_RELOAD") == "1":
        # Development: a proxy runs the server as a child and restarts it
        # when the source changes, so the client never reconnects.
        from . import early
        from .devproxy import main as reload_main
        return reload_main(sys.argv[1:], stdin=early.state.stdin)

    if args.command is None or args.command == "serve":
        # Honour the flag whether it was given at the top level
        # (`eda-agent --no-dashboard`) or on the serve subcommand
        # (`eda-agent serve --no-dashboard`). Either form should work.
        no_dash = bool(
            getattr(args, "no_dashboard", False)
            or getattr(args, "headless", False)
        )
        return serve_mcp(no_dashboard=no_dash)

    # Lazy import -- keeps the hot stdio path free of CLI-only deps.
    from . import cli

    if args.command == "scripts-path":
        return cli.cmd_scripts_path()
    if args.command == "install-scripts":
        return cli.cmd_install_scripts(dest=args.dest, force=args.force)
    if args.command == "easyeda-extension":
        return cli.cmd_easyeda_extension(args.action, out=args.out)
    if args.command == "relaunch":
        return cli.cmd_relaunch(prjscr=args.prjscr, dry_run=args.dry_run,
                                force=args.force, restart=args.restart)
    if args.command == "update":
        return cli.cmd_update(check_only=args.check, assume_yes=args.yes,
                              relaunch=not args.no_relaunch)
    if args.command == "dashboard":
        from .web.dashboard import main as dashboard_main
        return dashboard_main([
            "--host", args.host,
            "--port", str(args.port),
            *(["--debug"] if args.debug else []),
        ])
    if args.command == "stop-dashboard":
        # Read the PID written by the dashboard process and SIGTERM it.
        # No PID file = no dashboard running -> success (idempotent stop).
        import os as _os, signal as _sig
        pid_path = get_config().workspace_dir / "dashboard.pid"
        if not pid_path.exists():
            print("dashboard.pid not found -- dashboard not running "
                  "(or workspace mismatch).")
            return 0
        try:
            pid = int(pid_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError) as e:
            print(f"could not read dashboard.pid: {e}")
            return 1
        try:
            if sys.platform == "win32":
                # On Windows, SIGTERM isn't honoured for native procs;
                # use TerminateProcess via taskkill for reliability.
                import subprocess as _sp
                from .noconsole import no_window
                _sp.run(["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True, check=False, **no_window())
            else:
                _os.kill(pid, _sig.SIGTERM)
            print(f"stopped dashboard pid {pid}")
            try: pid_path.unlink()
            except OSError: pass
            return 0
        except Exception as e:
            print(f"could not stop dashboard pid {pid}: {e}")
            return 1
    if args.command == "altium365-login":
        import webbrowser
        from .altium365 import Altium365Error, browser_login, read_environment
        try:
            print(browser_login(read_environment(), webbrowser.open))
            return 0
        except Altium365Error as exc:
            print(f"Not signed in: {exc}")
            return 1
    if args.command == "usage":
        import json as _json
        from .diag import usage
        report = usage.summary(args.days, top=args.top)
        if args.json:
            print(_json.dumps(report, indent=2))
            return
        tot = report["total"]
        print(f"Last {args.days} day(s): {tot['calls']} calls, about "
              f"{tot['tokens']:,} tokens ({tot['in']:,} written, {tot['out']:,} read"
              f"{', ' + format(tot['images'], ',') + ' in images' if tot['images'] else ''})"
              + ("" if report["enabled"] else "  [recording is off]"))
        print(f"{'tool':44} {'calls':>6} {'tokens':>10} {'avg':>7} {'avg ms':>7}")
        for r in report["tools"]:
            print(f"{r['tool'][:44]:44} {r['calls']:>6} {r['tokens']:>10,} "
                  f"{r['avg_tokens']:>7,} {r['avg_ms']:>7,}")
        return

    if args.command == "altium365-logout":
        from .altium365 import forget_login, read_environment
        path = read_environment().saved_login
        try:
            gone = forget_login(path)
        except OSError as exc:
            print(f"Could not remove {path}: {exc}")
            return 1
        print(f"Signed out: removed {path}." if gone else "No saved Nexar login.")
        return 0
    if args.command == "sdk-reach":
        import json
        from .diag import sdk_reach
        path = sdk_reach.index_path()
        if not path.is_file():
            print(f"No SDK index at {path}. It is made from an Altium install "
                  "(reference/altium_sdk/dump_sdk.ps1); set EDA_AGENT_SDK_INDEX "
                  "to point at one.")
            return 1
        rows = sdk_reach.measure(sdk_reach.SdkIndex(path))
        if args.json:
            print(json.dumps(sdk_reach.as_dict(rows), indent=2))
        else:
            print(sdk_reach.report(rows, args.detail))
        return 0
    if args.command == "calc":
        return cli.cmd_calc(args.name, args.inputs, as_json=args.json)
    if args.command == "perf":
        from .diag.performance import report
        path = args.log or get_config().workspace_dir / "activity.log"
        return report(path, args.prefix, args.json)
    if args.command in ("health", "doctor"):
        from .diag.checks import format_report, overall_exit_code
        if args.command == "health":
            from .diag.health import run_health_checks
            checks = run_health_checks()
            title = "eda-agent health"
        else:
            from .diag.doctor import run_doctor_checks
            checks = run_doctor_checks(library_paths=args.library)
            title = "eda-agent doctor"

        emit_json = bool(getattr(args, "json", False))
        if emit_json:
            import json as _json
            payload = {
                "title": title,
                "checks": [
                    {
                        "name": c.name,
                        "status": c.status.value,
                        "message": c.message,
                        "fix": c.fix,
                        "severity": c.severity.value,
                    }
                    for c in checks
                ],
            }
            print(_json.dumps(payload, indent=2))
        else:
            print(format_report(checks, title=title))
        return overall_exit_code(checks)

    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
